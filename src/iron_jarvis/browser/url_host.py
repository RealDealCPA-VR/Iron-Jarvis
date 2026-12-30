"""The host a browser will go to for a web address: ONE reading for every gate.

Python's ``urlsplit`` and a browser read some addresses differently. A browser
follows the WHATWG URL rules, where for ``http``, ``https``, ``ws``, ``wss``,
``ftp`` and ``file`` a backslash is a slash, so
``https://evil.example\\@allowed.example/`` goes to ``evil.example`` while
``urlsplit`` names ``allowed.example`` (the backslash is part of a user name
to it). A browser also drops tabs and line breaks anywhere in an address,
skips any number of slashes after ``https:`` (``https:\\\\evil.example`` and
``https:/evil.example`` both go to ``evil.example``), and decodes ``%``
escapes in a host name. A gate that read the address the Python way would
judge one site while the browser opened another.

So every destination gate (``protocol._host_and_port`` and so the own-pages
and this-computer checks, ``jarvis_sites.host_of``, the computer-use domain
allowlist) reads the host through :func:`parse` here, and the one place an
address is handed to the browser (``protocol.navigate_params`` and
``protocol.create_tab_params``) sends the address :func:`destination` cleaned
and refuses one this module cannot read without doubt. Pure; no I/O.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from encodings import idna as _idna
from urllib.parse import unquote

#: The schemes for which a browser reads ``\\`` as ``/`` and always expects a host.
SPECIAL_SCHEMES: frozenset[str] = frozenset({"http", "https", "ws", "wss", "ftp", "file"})

#: The port a scheme implies (a browser drops it from the address).
DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}

#: The four letters Python's own ``idna`` codec (the old IDNA 2003 rules) turns
#: into other letters while a browser keeps them (ß, final sigma ς and the two
#: invisible joiners). A host with one of them is left as it is here; the
#: site table refuses it in its own words (``jarvis_sites.ascii_host``).
READ_TWO_WAYS: frozenset[str] = frozenset("ßς\u200c\u200d")

_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")
#: Leading and trailing "C0 control or space" a browser strips.
_C0_OR_SPACE = "".join(chr(c) for c in range(0x21))
#: Characters a browser removes from anywhere in an address.
_TAB_OR_NEWLINE = {ord("\t"): None, ord("\n"): None, ord("\r"): None}
#: Full stops a browser's name mapping reads as ".".
_DOT_LIKE = {ord("\u3002"): ".", ord("\uff0e"): ".", ord("\uff61"): "."}
#: WHATWG URL Standard forbidden domain code points (C0 controls, space, DEL,
#: `%`, `#`, `/`, `:`, `<`, `>`, `?`, `@`, `[`, `\`, `]`, `^`, `|`). Checked
#: after nameprep/NFKC so fullwidth delimiters (`／`, `？`, `＃`, `＠`, `＼`)
#: cannot smuggle host/path splits past allowlists (C10-C5).
_FORBIDDEN_DOMAIN_CP = re.compile(r"[\x00-\x20\x7f#%/:<>?@\[\\\]^|]")


@dataclass(frozen=True)
class BrowserAddress:
    """An address as a browser reads it.

    ``host`` is lower case, ``%`` escapes decoded, IPv6 without brackets, an
    IPv4 address in any spelling (``127.1``, ``0x7f.0.0.1``) written as a
    dotted quad; ``""`` when there is none. ``port`` is the port written in
    the address, ``None`` when none is (or it is the scheme's own).
    ``problem`` is a short reason the address cannot be read without doubt
    (a user name before the host, a ``%`` in the host, a bad port, no host
    for a web scheme); ``""`` when it can.
    """

    text: str
    scheme: str
    host: str
    port: int | None
    has_authority: bool
    userinfo: bool
    problem: str
    bad_port: bool = False

    @property
    def special(self) -> bool:
        return self.scheme in SPECIAL_SCHEMES

    def port_or_default(self) -> int | None:
        return self.port if self.port is not None else DEFAULT_PORTS.get(self.scheme)


def clean(url: object) -> str:
    """``url`` as a browser holds it before it reads the parts: leading and
    trailing control characters and spaces dropped, tabs and line breaks
    removed everywhere, and (for a special scheme) every ``\\`` before the
    query or fragment turned into ``/``. Pure."""
    text = str(url or "").strip(_C0_OR_SPACE).translate(_TAB_OR_NEWLINE)
    match = _SCHEME.match(text)
    if match and match.group(0)[:-1].lower() in SPECIAL_SCHEMES:
        cut = min((i for i in (text.find("?"), text.find("#")) if i >= 0), default=len(text))
        text = text[:cut].replace("\\", "/") + text[cut:]
    return text


_IPV4_HEX = re.compile(r"0[xX][0-9A-Fa-f]*")
_IPV4_OCT = re.compile(r"0[0-7]+")
_IPV4_DEC = re.compile(r"0|[1-9][0-9]*")


def _ipv4(host: str) -> ipaddress.IPv4Address | None:
    """An IPv4 address in a browser's lenient spellings, or ``None``. Never raises."""
    pieces = host.split(".")
    if pieces and pieces[-1] == "":
        pieces = pieces[:-1]
    if not 1 <= len(pieces) <= 4:
        return None
    numbers: list[int] = []
    for piece in pieces:
        if not piece or not piece.isascii():
            return None
        try:
            if _IPV4_HEX.fullmatch(piece):
                number = int(piece[2:] or "0", 16)
            elif _IPV4_OCT.fullmatch(piece):
                number = int(piece, 8)
            elif _IPV4_DEC.fullmatch(piece):
                number = int(piece, 10)
            else:
                return None
        except ValueError:
            return None
        numbers.append(number)
    if any(n < 0 or n > 255 for n in numbers[:-1]):
        return None
    if numbers[-1] < 0 or numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    value = numbers[-1]
    for index, number in enumerate(numbers[:-1]):
        value += number * 256 ** (3 - index)
    if not 0 <= value <= 0xFFFFFFFF:
        return None
    try:
        return ipaddress.IPv4Address(value)
    except (ValueError, ipaddress.AddressValueError):
        return None


def _map_name(host: str) -> str:
    """A host name's letters as a browser maps them before it looks the name
    up: wide and look-alike forms to their plain ones (``ｌｏｃａｌｈｏｓｔ`` is
    ``localhost``), the ideographic full stops to ``.``, lower case. A name
    with one of :data:`READ_TWO_WAYS` is only lower-cased."""
    text = host.translate(_DOT_LIKE)
    if text.isascii():
        return text.lower()
    if any(ch in READ_TWO_WAYS for ch in text):
        return text.lower()
    try:
        labels = [_idna.nameprep(label) if label else label for label in text.split(".")]
    except UnicodeError:
        return unicodedata.normalize("NFKC", text).lower()
    return ".".join(labels).lower()


def _browser_host(raw: str, special: bool) -> tuple[str, str]:
    """``(host, problem)`` for the host part of an authority."""
    if raw.startswith("["):
        end = raw.find("]")
        if end <= 0:
            return raw[1:].lower(), "an unfinished [ ] address"
        inner = raw[1:end].lower()
        if "%" in inner:
            return "", "an invalid [ ] address"
        try:
            return str(ipaddress.IPv6Address(inner)), ""
        except ValueError:
            return "", "an invalid [ ] address"
    if not special:
        return raw.lower(), ""
    problem = ""
    text = raw
    if "%" in text:
        problem = "a % sign in the site's name"
        try:
            text = unquote(text, errors="strict")
        except UnicodeDecodeError:
            return "", problem
    text = _map_name(text)
    if _FORBIDDEN_DOMAIN_CP.search(text) or _FORBIDDEN_DOMAIN_CP.search(unicodedata.normalize("NFKC", text)):
        return "", problem or "forbidden characters in the site's name"
    if text and text.rstrip(".") and text.rstrip(".").rsplit(".", 1)[-1][:1].isdigit():
        found = _ipv4(text)
        if found is not None:
            text = str(found)
    return text, problem


def parse(url: object) -> BrowserAddress:
    """Read ``url`` the way a browser does (the WHATWG URL rules, for the
    parts a gate needs: scheme, host, port). Never raises."""
    text = clean(url)
    match = _SCHEME.match(text)
    if not match:
        return BrowserAddress(text, "", "", None, False, False, "")
    scheme = match.group(0)[:-1].lower()
    rest = text[match.end():]
    special = scheme in SPECIAL_SCHEMES
    if scheme == "file":
        if not rest.startswith("//"):
            return BrowserAddress(text, scheme, "", None, False, False, "")
        authority = re.split(r"[/?#]", rest[2:], maxsplit=1)[0]
        host = "" if re.fullmatch(r"[A-Za-z][:|]", authority) else authority.lower()
        if host == "localhost":
            host = ""
        return BrowserAddress(text, scheme, host, None, True, "@" in authority, "")
    if special:
        rest = rest.lstrip("/")
    elif rest.startswith("//"):
        rest = rest[2:]
    else:
        return BrowserAddress(text, scheme, "", None, False, False, "")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    userinfo, at, hostport = authority.rpartition("@")
    problems: list[str] = []
    if at:
        problems.append("a user name in front of the site's name")
    if hostport.startswith("["):
        end = hostport.find("]")
        raw_host = hostport[: end + 1] if end >= 0 else hostport
        after = hostport[end + 1:] if end >= 0 else ""
        raw_port = after[1:] if after.startswith(":") else None
        if after and not after.startswith(":"):
            problems.append("text after the [ ] address")
    else:
        raw_host, colon, port_text = hostport.partition(":")
        raw_port = port_text if colon else None
    host, problem = _browser_host(raw_host, special)
    if problem:
        problems.append(problem)
    port: int | None = None
    bad_port = False
    if raw_port:
        if raw_port.isascii() and raw_port.isdigit() and int(raw_port) <= 65535:
            port = int(raw_port)
            if port == DEFAULT_PORTS.get(scheme):
                port = None
        else:
            problems.append("a port that is not a number from 0 to 65535")
            bad_port = True
    if special and not host.strip("."):
        problems.append("no site name")
    return BrowserAddress(text, scheme, host, port, True, bool(at), "; ".join(problems), bad_port)


def unwrap_nested(url: object) -> str:
    """Strip ALL leading ``blob:``, ``filesystem:``, and ``view-source:``
    wrapper schemes in a single O(N) pointer pass so arbitrarily deep chains
    reveal the inner origin for ``host_and_port``, ``local_page_kind``, and
    ``unsupported_page_scheme`` checks (C13-C8, C17-C9)."""
    text = clean(url)
    low = text.lower()
    pos = 0
    n = len(text)
    while pos < n:
        while pos < n and ord(low[pos]) <= 0x20:
            pos += 1
        if low.startswith("blob:", pos):
            pos += 5
        elif low.startswith("filesystem:", pos):
            pos += 11
        elif low.startswith("view-source:", pos):
            pos += 12
        else:
            break
    return clean(text[pos:]) if pos else text


def host_and_port(url: object) -> tuple[str, int | None] | None:
    """The host and port a browser would go to for ``url`` (the scheme's
    own port when none is written), or ``None`` when it names no host or its
    port is not a port. An address with no scheme and no host
    (``localhost:3000``) is also read as ``http://`` the way a person typing
    it means it."""
    text = unwrap_nested(url)
    if not text:
        return None
    has_scheme = bool(_SCHEME.match(text))
    if not has_scheme and text.startswith(("/", "\\")):
        # C22-C5: single-slash root-relative (`/etc/passwd`) and triple-slash
        # (`///etc/passwd`) paths name local paths rather than a host authority;
        # protocol-relative (`//host:port/...`) and UNC/mixed-slash (`\\host\...`,
        # `\/host/...`, `/\host/...`) evaluate as `http:` so `own_app_page` and
        # `local_page_kind` always extract the true authority.
        if not text.startswith(("//", "\\\\", "\\/", "/\\")) or (len(text) >= 3 and text[2] in "/\\"):
            return None
        stripped = text.lstrip("/\\")
        readings = [f"http:{text}", f"http://{stripped}"] if stripped else [text]
    elif "//" in text:
        readings = [text]
    else:
        readings = [text, f"http://{text}"]
    for reading in readings:
        found = parse(reading)
        if not found.host or found.bad_port:
            continue
        return found.host, found.port_or_default()
    return None


def destination(url: object) -> tuple[str, str]:
    """``(address, problem)``: the address to hand to the browser, cleaned
    as the browser would clean it (so the address sent is the address
    judged), and ``""`` or the reason it is refused. Only an address with a
    web scheme is judged here; any other scheme passes through cleaned (the
    scheme checks are the caller's)."""
    text = clean(url)
    found = parse(text)
    if found.special and found.scheme != "file" and found.problem:
        return text, found.problem
    return text, ""


__all__ = [
    "DEFAULT_PORTS",
    "READ_TWO_WAYS",
    "SPECIAL_SCHEMES",
    "BrowserAddress",
    "clean",
    "destination",
    "host_and_port",
    "parse",
]
