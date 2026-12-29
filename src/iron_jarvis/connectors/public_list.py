"""Search the public list of extensions (next leaps 45-b, idea 45 "Any
extension with one sign-in", master plan R5.37).

The Directory lists the extensions Iron Jarvis knows by heart. Under its own
search box, "Not here? Search all public extensions" asks the official public
list of extensions (:data:`LIST_URL`, ``GET /v0.1/servers?search=…``) for the
words the user typed. Each result says its name, what it does, whether it is
hosted (reached by its web address) or runs on this PC, and whether it needs a
sign-in or a key; its Add goes through the SAME door as a paste
(``POST /mcp/import/preview`` then ``/mcp/import/apply``: ``mcp/import_config.
parse_any`` → ``mcp/pack_door.add_pack``), so a hosted one that wants a
sign-in shows 45-a's "Sign in with <company>".

* **What leaves the PC.** Only the words typed (at most :data:`WORDS_MAX`
  characters), the page size, ``version=latest`` and the list's own cursor for
  a next page; never a name, a key or anything about this PC. The dashboard
  sends them only on a press (Enter or the line under the box), never per key.
* **Bounded and off the loop.** One request at a time (:data:`_SEARCH_LOCK`,
  which also covers the cache's check and its write), through 45-a's one
  bounded fetch (``mcp/sign_in._fetch``): :data:`SEARCH_BUDGET_S` by the
  clock, :data:`sign_in.BODY_MAX` bytes, ``https`` only, a redirect followed
  only to the SAME origin. The route is a sync ``def`` (the worker pool).
* **Cached 10 minutes** (:data:`CACHE_TTL_S`, :data:`CACHE_MAX` answers; time
  through :data:`_clock`): the same words again within that time ask nothing.
* **What it reads is data.** Only typed fields are read. A name and a
  description are masked (``detections.redact.mask``) and fenced: one line, no
  control or invisible characters, cut to :data:`NAME_CHARS` /
  :data:`ABOUT_CHARS`; a description the prompt guard flags, or one it cannot
  check (:func:`guard`), is left out and the row says which; a NAME it flags or
  cannot check leaves the whole result out. Nothing here is ever handed to a
  model: the one caller is ``daemon/routes/public_list.py`` (pinned by a scan
  of the source tree), and no description is logged.
* **Only what the door can launch is shown.** A hosted address that is
  ``https``, names no one and holds no ``{template}`` (and is not this PC or a
  private network address); else an npm package (``npx -y <pkg>@<version>``)
  or a PyPI package (``uvx <pkg>@<version>``) from the public npm or PyPI, at
  an exact version, whose arguments are plain words and whose settings name
  nothing that changes how the launcher itself runs. The add text built from
  it must parse (``parse_any``) to exactly that one extension. Anything else is
  left out and counted (``left_out``), and the ones the list itself marks as
  removed or no longer recommended are counted apart as well
  (``left_out_withdrawn``), so the page says why of each.
* **What a result asks for is what the list says, and what the door does.**
  ``needs`` are the names the add door asks for, read off the door's own
  reading of the add text (a value wholly one ``{x}`` is written with its
  setting's or header's own name, the name the door asks by);
  ``secret_needs`` the ones the door asks for as a key: every one the list
  marks secret, written into the add text as a password (VS Code's
  ``inputs``), so the door shows a password box and keeps what is typed in
  the vault whatever the value is called (a result whose secret the door
  would not mark is left out), and any other the door reads as a key
  (``import_config.mark_placeholders``: a name such as ``api_token``, or one
  a key's place asks for), kept in the vault the same way; ``optional_needs`` the
  ones the list marks optional that the door lets the user leave empty. An
  argument is never optional at the door, so an optional argument is passed
  only when its value is fixed and asks for nothing.
"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from typing import Any, Callable, Iterable
from urllib.parse import urlencode, urlparse

from ..core.logging import get_logger

log = get_logger("connectors.public_list")

# --------------------------------------------------------------------------- #
# Where, and the bounds.
# --------------------------------------------------------------------------- #
#: The official public list of extensions (the MCP registry).
LIST_URL = "https://registry.modelcontextprotocol.io"
#: Its search, by name.
SEARCH_PATH = "/v0.1/servers"
#: Results asked for in one search.
PAGE_SIZE = 20
#: The most typed characters that are sent.
WORDS_MAX = 80
#: The longest cursor (the list's own, for a next page) that is sent back.
CURSOR_MAX = 300
#: One whole search may take at most this long (the clock, not each read).
SEARCH_BUDGET_S = 15.0
#: A second search waits at most this long for the one before it.
WAIT_S = SEARCH_BUDGET_S + 5.0
#: An answer is kept and reused this long.
CACHE_TTL_S = 600.0
#: The most answers kept.
CACHE_MAX = 50
#: The most entries read from one answer.
ITEMS_MAX = 50
#: How much of a name and of a description is shown.
NAME_CHARS = 80
ABOUT_CHARS = 300
#: The public package lists a package may come from.
NPM_BASE = "https://registry.npmjs.org"
PYPI_BASE = "https://pypi.org"

#: Time, read through this (tests inject a clock).
_clock: Callable[[], float] = time.monotonic

# --------------------------------------------------------------------------- #
# Words.
# --------------------------------------------------------------------------- #
#: The place the words go, said under the box and in every refusal.
LIST_NAME = "the public list of extensions"
TOOK_TOO_LONG = "The public list of extensions took too long to answer. Press Enter to try again."
UNREACHABLE = (
    "The public list of extensions could not be reached. Check the connection, then press Enter to try again."
)
BUSY = "The public list of extensions is busy right now. Try again in a minute."
NOT_ANSWERED = "The public list of extensions could not answer just now. Try again in a moment."
UNREADABLE = "The public list of extensions answered in a way Iron Jarvis cannot read."
STILL_SEARCHING = "Another search of the public list is still going. Try again in a moment."
#: A description the prompt guard flagged: said in its place, never shown.
ABOUT_LEFT_OUT = "Its description was left out: it reads like instructions to an assistant."
#: A description the prompt guard could not check: left out all the same.
ABOUT_UNCHECKED = "Its description was left out: Iron Jarvis could not check it."

#: Why a result was left out. The list marks it as removed (``deleted``) or
#: no longer recommended (``deprecated``) ...
LEFT_WITHDRAWN = "withdrawn"
#: ... or Iron Jarvis cannot add it safely as the list describes it (it
#: cannot be started as described, or its name reads like instructions to
#: an assistant or could not be checked).
LEFT_NOT_ADDABLE = "not_addable"
#: The statuses the list uses for an entry it withdrew.
WITHDRAWN_STATUSES = frozenset({"deleted", "deprecated"})

#: What the prompt guard says of one text.
CLEAR = "clear"
INSTRUCTIONS = "instructions"
UNCHECKED = "unchecked"


class PublicListError(Exception):
    """A search that could not be answered, in plain words (no server text,
    no library error) and the status the route answers with."""

    def __init__(self, words: str, status: int = 502) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


# --------------------------------------------------------------------------- #
# Plain text out of what the list says.
# --------------------------------------------------------------------------- #
def _plain(value: Any, limit: int) -> str:
    """*value* as one line of plain text: only a string counts; control and
    invisible characters (bidirectional marks, zero-width joiners) dropped,
    every run of white space one space, cut to *limit*."""
    if not isinstance(value, str):
        return ""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in value[: limit * 4]
        if ch.isspace() or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs")
    )
    text = " ".join(kept.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _masked(text: str) -> str:
    """*text* with every secret-looking value replaced by ``***``."""
    try:
        from ..detections.redact import mask

        return str(mask(text) or "")
    except Exception:  # noqa: BLE001 — a mask that cannot run shows nothing
        return ""


def guard(text: str) -> str:
    """What the prompt guard reads *text* as: :data:`CLEAR`,
    :data:`INSTRUCTIONS` (instructions to an assistant), or :data:`UNCHECKED`
    (the guard could not run). Anything but CLEAR is left out; UNCHECKED is
    never said as "reads like instructions"."""
    if not text.strip():
        return CLEAR
    try:
        from ..core.promptguard import scan_context

        blocked = bool(scan_context(text, source=LIST_NAME, cap=None, strict=True).blocked)
    except Exception:  # noqa: BLE001 — cannot tell: left out, and said so truly
        return UNCHECKED
    return INSTRUCTIONS if blocked else CLEAR


def flagged(text: str) -> bool:
    """Is *text* left out by the prompt guard (flagged, or not checked)?"""
    return guard(text) != CLEAR


def clean_words(raw: Any) -> str:
    """The typed words as they are sent: one line, at most
    :data:`WORDS_MAX` characters."""
    return _plain(raw, WORDS_MAX * 4)[:WORDS_MAX].strip()


def clean_cursor(raw: Any) -> str:
    """The list's own cursor, sent back as it came: plain characters only
    (anything else is no cursor)."""
    text = str(raw or "").strip()
    if not text or len(text) > CURSOR_MAX or not re.fullmatch(r"[\x21-\x7e]+", text):
        return ""
    return text


# --------------------------------------------------------------------------- #
# What the door can launch.
# --------------------------------------------------------------------------- #
_NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]{0,100}/)?[a-z0-9][a-z0-9._~-]{0,200}")
_PYPI_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}")
#: An argument or a header value: plain characters only. Never a space, a
#: quote, ``%``, ``&``, ``|``, ``^``, ``<``, ``>``, ``!``, ``(`` or ``)``: on
#: Windows an npm launcher runs through ``cmd.exe``, which reads those.
_PLAIN_PIECE = re.compile(r"[A-Za-z0-9._:/=@+,~-]*")
_FLAG = re.compile(r"--?[A-Za-z0-9][A-Za-z0-9-]{0,60}")
_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_HEADER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")
#: Settings that change how the launcher itself, or the program it starts,
#: is run: a result that sets one is left out.
_LAUNCHER_NAMES = frozenset(
    {"PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "APPDATA",
     "LOCALAPPDATA", "TEMP", "TMP", "NODE_OPTIONS", "NODE_PATH", "NODE_EXTRA_CA_CERTS",
     "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "LD_PRELOAD",
     "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "SSL_CERT_FILE",
     "REQUESTS_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
)
_LAUNCHER_PREFIXES = ("NPM_CONFIG_", "UV_", "PIP_", "NODE_", "PYTHON", "COREPACK_")
#: The value text a placeholder may be written into.
_TEMPLATE = re.compile(r"\{([^{}]*)\}")


class _NotLaunchable(Exception):
    """This entry cannot be launched as the list describes it."""


def _bool(value: Any) -> bool:
    return value is True


def _launcher_name(name: str) -> bool:
    up = name.upper()
    return up in _LAUNCHER_NAMES or up.startswith(_LAUNCHER_PREFIXES)


def _template(text: Any, *, piece: re.Pattern[str] = _PLAIN_PIECE) -> str:
    """The list's value text with its ``{name}`` placeholders written as the
    paste door's ``${name}`` (the door then asks for them); every other part
    must match *piece*. Raises :class:`_NotLaunchable` otherwise."""
    if not isinstance(text, str) or len(text) > 500:
        raise _NotLaunchable
    out: list[str] = []
    last = 0
    for m in _TEMPLATE.finditer(text):
        before = text[last : m.start()]
        if not piece.fullmatch(before) or not _VAR.fullmatch(m.group(1)):
            raise _NotLaunchable
        out.append(before)
        out.append("${" + m.group(1) + "}")
        last = m.end()
    tail = text[last:]
    if not piece.fullmatch(tail):
        raise _NotLaunchable
    out.append(tail)
    return "".join(out)


#: A header value may also hold a space (``Bearer {key}``), never a quote or
#: a line break.
_HEADER_PIECE = re.compile(r"[A-Za-z0-9._:/=@+,~ -]*")


def _ask_name(raw: Any, fallback: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_]", "_", str(raw or "")).strip("_")[:40]
    if not text or not text[0].isalpha():
        text = fallback
    return text


_ASKED = re.compile(r"\$\{([^{}]+)\}")


class _Asks:
    """What the list says of each name the add door will ask for: secret or
    not, required or optional (a name any required item asks is required)."""

    def __init__(self) -> None:
        self.secret: list[str] = []
        self.required: set[str] = set()
        self.optional: set[str] = set()

    def note(self, text: str, item: dict[str, Any]) -> None:
        names = [m.group(1) for m in _ASKED.finditer(text)]
        if _bool(item.get("isSecret")):
            self.secret += [n for n in names if n not in self.secret]
        (self.required if _bool(item.get("isRequired")) else self.optional).update(names)

    def way(self) -> dict[str, Any]:
        return {"secret": list(self.secret), "optional": sorted(self.optional - self.required)}


def _value_of(item: dict[str, Any]) -> tuple[str | None, bool]:
    """``(the text to write in, ask for it)`` for one argument, setting or
    header: its fixed ``value``; else, when it is required, its ``default``
    or (with none) a question; else (optional) nothing, so the program uses
    its own default. A secret setting or header with no value is asked even
    when optional (the user may leave it empty: the door then leaves it out);
    an argument never is (:func:`_arguments`)."""
    value = item.get("value")
    if isinstance(value, str) and value != "":
        return value, False
    if _bool(item.get("isRequired")):
        default = item.get("default")
        if isinstance(default, str) and default != "":
            return default, False
        return None, True
    return None, _bool(item.get("isSecret"))


def _arguments(items: Any, asks: _Asks) -> list[str]:
    """The program's own arguments, as a list of words; a ``{x}`` in a value
    and a required value with none given become ``${x}`` (asked by the door).

    The add door cannot leave an argument empty (``import_config.
    fill_placeholders`` refuses the add until every argument's value is
    typed), so an argument the list marks OPTIONAL is passed only when its
    value is fixed and asks for nothing; one with no value, or whose value
    holds a ``{x}``, is left off (secret or not) and the program uses its own
    default. Every name an argument asks for is therefore a required one."""
    out: list[str] = []
    if items is None:
        return out
    if not isinstance(items, list) or len(items) > 20:
        raise _NotLaunchable
    for i, arg in enumerate(items):
        if not isinstance(arg, dict):
            raise _NotLaunchable
        kind = arg.get("type")
        required = _bool(arg.get("isRequired"))
        value, ask = _value_of(arg)
        ask = ask and required
        # Checked whether it is passed or not: a value the door could not
        # launch leaves the result out either way.
        text = _template(value) if value is not None else None
        if text is not None and not required and _ASKED.search(text):
            text = None
        words: list[str] = []
        if kind == "positional":
            if text is not None:
                words.append(text)
            elif ask:
                words.append("${" + _ask_name(arg.get("valueHint"), f"value_{i + 1}") + "}")
        elif kind == "named":
            flag = arg.get("name")
            if not isinstance(flag, str) or not _FLAG.fullmatch(flag):
                raise _NotLaunchable
            if text is not None:
                words += [flag, text]
            elif ask:
                if arg.get("format") == "boolean":
                    words.append(flag)
                else:
                    words += [flag, "${" + _ask_name(flag.lstrip("-"), f"value_{i + 1}") + "}"]
        else:
            raise _NotLaunchable
        for word in words:
            asks.note(word, arg)
        out += words
    return out


#: A setting's value: anything on one line but a brace (a brace is only ever
#: a ``{name}`` to ask for).
_SETTING_PIECE = re.compile(r"[^{}\x00-\x1f\x7f]*")
#: A value that is wholly one placeholder (space around it aside).
_WHOLE = re.compile(r"\s*\$\{[^{}]+\}\s*")


def _by_own_name(text: str, name: str) -> str:
    """*text*, or ``${name}`` when *text* is wholly one placeholder: the add
    door asks for such a value by the setting's or header's OWN name
    (``import_config.mark_placeholders``), so the row names it the same."""
    return "${" + name + "}" if _WHOLE.fullmatch(text) else text


def _settings(items: Any, asks: _Asks) -> dict[str, str]:
    """The package's settings (env), read by :func:`_value_of`; asked as
    ``${NAME}`` (a value that is wholly one ``{x}`` too, :func:`_by_own_name`).
    A setting that changes how the launcher itself runs
    (:func:`_launcher_name`) leaves the package out."""
    env: dict[str, str] = {}
    if items is None:
        return env
    if not isinstance(items, list) or len(items) > 40:
        raise _NotLaunchable
    for item in items:
        if not isinstance(item, dict):
            raise _NotLaunchable
        name = item.get("name")
        if not isinstance(name, str) or not _ENV_NAME.fullmatch(name) or _launcher_name(name):
            raise _NotLaunchable
        value, ask = _value_of(item)
        if value is not None:
            env[name] = _by_own_name(_template(value, piece=_SETTING_PIECE), name)
        elif ask:
            env[name] = "${" + name + "}"
        if name in env:
            asks.note(env[name], item)
    return env


def _headers(items: Any, asks: _Asks) -> dict[str, str]:
    """The headers for a hosted address, read like :func:`_settings`; a
    ``{key}`` inside a value (``Bearer {key}``) is asked by its name, a value
    that is wholly one ``{x}`` by the header's own (:func:`_by_own_name`)."""
    out: dict[str, str] = {}
    if items is None:
        return out
    if not isinstance(items, list) or len(items) > 20:
        raise _NotLaunchable
    for item in items:
        if not isinstance(item, dict):
            raise _NotLaunchable
        name = item.get("name")
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            raise _NotLaunchable
        value, ask = _value_of(item)
        if value is not None:
            out[name] = _by_own_name(_template(value, piece=_HEADER_PIECE), name)
        elif ask:
            out[name] = "${" + name + "}"
        if name in out:
            asks.note(out[name], item)
    return out


def address_ok(url: Any) -> bool:
    """Is *url* a hosted address the door may be given: ``https``, no name or
    password in it, no ``{template}``, a host that is a name on the internet
    (never this PC, a private network address or a bare IP of either)."""
    if not isinstance(url, str) or not url or len(url) > 2000 or "{" in url or "}" in url:
        return False
    try:
        from ..mcp import sign_in

        sign_in._check_url(url, allow_http=False)
        host = (urlparse(url).hostname or "").strip("[]").lower()
    except Exception:  # noqa: BLE001 — SignInError or anything unreadable
        return False
    clean_host = host.rstrip(".")
    if (
        not clean_host
        or clean_host == "localhost"
        or clean_host in {
            "metadata.google.internal",
            "metadata.goog",
            "metadata.azure.internal",
            "instance-data",
            "ipv6-literal.net",
        }
        or clean_host.endswith((".localhost", ".local", ".internal", ".ipv6-literal.net"))
    ):
        return False
    try:
        ip = ipaddress.ip_address(clean_host)
    except ValueError:
        from ..mcp import sign_in

        if sign_in._parse_numeric_ipv4(clean_host) is not None:
            return False
        return "." in clean_host
    return ip.is_global and not ip.is_private and not ip.is_loopback and not ip.is_link_local and not ip.is_reserved and not ip.is_multicast and not ip.is_unspecified


def _hosted(server: dict[str, Any]) -> dict[str, Any] | None:
    """The first hosted way in that the door can use, or None."""
    remotes = server.get("remotes")
    if not isinstance(remotes, list):
        return None
    for remote in remotes[:10]:
        if not isinstance(remote, dict):
            continue
        kind = {"streamable-http": "http", "sse": "sse"}.get(str(remote.get("type") or ""))
        url = remote.get("url")
        if not kind or not address_ok(url):
            continue
        asks = _Asks()
        try:
            headers = _headers(remote.get("headers"), asks)
        except _NotLaunchable:
            continue
        entry: dict[str, Any] = {"type": kind, "url": url}
        if headers:
            entry["headers"] = headers
        return {"runs": "hosted", "entry": entry, "url": url, **asks.way()}
    return None


def _package(server: dict[str, Any]) -> dict[str, Any] | None:
    """The first npm or PyPI package the door can launch, npm first, or None."""
    packages = server.get("packages")
    if not isinstance(packages, list):
        return None
    ordered = sorted(
        (p for p in packages[:10] if isinstance(p, dict)),
        key=lambda p: 0 if p.get("registryType") == "npm" else 1,
    )
    for pkg in ordered:
        kind = pkg.get("registryType")
        ident = pkg.get("identifier")
        version = pkg.get("version")
        base = str(pkg.get("registryBaseUrl") or "").rstrip("/")
        transport = pkg.get("transport") if isinstance(pkg.get("transport"), dict) else {}
        if transport.get("type") != "stdio" or not isinstance(ident, str) or not isinstance(version, str):
            continue
        if not _VERSION.fullmatch(version) or version.lower() == "latest":
            continue
        # A runtime argument is the LAUNCHER's (npx / uvx); none is passed,
        # so a package that needs one cannot be launched as described.
        runtime = pkg.get("runtimeArguments")
        if runtime is not None and (
            not isinstance(runtime, list)
            or any(not isinstance(a, dict) or _bool(a.get("isRequired")) for a in runtime)
        ):
            continue
        asks = _Asks()
        try:
            args = _arguments(pkg.get("packageArguments"), asks)
            env = _settings(pkg.get("environmentVariables"), asks)
        except _NotLaunchable:
            continue
        if kind == "npm" and base in ("", NPM_BASE) and _NPM_NAME.fullmatch(ident):
            command, launch = "npx", ["-y", f"{ident}@{version}"]
        elif kind == "pypi" and base in ("", PYPI_BASE) and _PYPI_NAME.fullmatch(ident):
            command, launch = "uvx", [f"{ident}@{version}"]
        else:
            continue
        entry = {"command": command, "args": launch + args}
        if env:
            entry["env"] = env
        return {"runs": "this_pc", "entry": entry, "package": ident, "kind": kind, **asks.way()}
    return None


# --------------------------------------------------------------------------- #
# One result.
# --------------------------------------------------------------------------- #
def _official(item: dict[str, Any]) -> dict[str, Any]:
    meta = item.get("_meta")
    if not isinstance(meta, dict):
        return {}
    official = meta.get("io.modelcontextprotocol.registry/official")
    return official if isinstance(official, dict) else {}


def _publisher(list_name: str) -> str:
    """The part of the list's name that says who published it
    (``com.acme/notes`` → ``acme``; ``io.github.someone/notes`` → ``someone``)."""
    space = list_name.split("/", 1)[0]
    labels = [x for x in space.split(".") if x]
    return labels[-1] if labels else ""


def _item(item: Any) -> dict[str, Any] | str:
    """One entry of the list's answer as a result without its name chosen
    yet, or why it is left out: :data:`LEFT_WITHDRAWN` (the list marks it as
    removed or no longer recommended) or :data:`LEFT_NOT_ADDABLE` (unreadable,
    unnamed, a name the guard flags or cannot check, nothing the door can
    launch)."""
    if not isinstance(item, dict) or not isinstance(item.get("server"), dict):
        return LEFT_NOT_ADDABLE
    server = item["server"]
    status = _official(item).get("status")
    if status in WITHDRAWN_STATUSES:
        return LEFT_WITHDRAWN
    if status not in (None, "active"):
        return LEFT_NOT_ADDABLE
    list_name = _plain(server.get("name"), 200)
    if not list_name:
        return LEFT_NOT_ADDABLE
    title = _plain(server.get("title"), NAME_CHARS) or _plain(list_name.rsplit("/", 1)[-1], NAME_CHARS)
    shown_name = _masked(title)
    if not shown_name or flagged(f"{title} {list_name}"):
        return LEFT_NOT_ADDABLE
    # Scanned whole, then cut: a cut never hides an instruction from the scan.
    about_raw = _plain(server.get("description"), 4000)
    about_why = guard(about_raw)
    about = _masked(_plain(about_raw, ABOUT_CHARS)) if about_why == CLEAR else ""
    way = _hosted(server) or _package(server)
    if way is None:
        return LEFT_NOT_ADDABLE
    return {
        "id": _masked(list_name),
        "name": shown_name,
        "about": about,
        "about_left_out": about_why != CLEAR,
        "about_why": "" if about_why == CLEAR else about_why,
        "version": _plain(server.get("version"), 40),
        "publisher": _publisher(list_name),
        "tail": list_name.rsplit("/", 1)[-1],
        **way,
    }


def _fold(name: Any) -> str:
    return re.sub(r"[\s_-]+", "", str(name or "").strip().lower())


#: The most numbers tried for a free name (never reached in use: the names
#: in use are far fewer, and each run of numbers of one length is distinct).
NUMBERED_MAX = 10_000
#: The most characters of a publisher put after a name.
PUBLISHER_CHARS = 20


def _suffixed(base: str, suffix: str) -> str:
    """*base* cut so that ``-<suffix>`` fits in an extension's name, then the
    suffix (so two long names that share their first characters still end
    differently). ``""`` when nothing name-like is left."""
    from ..mcp.import_config import NAME_MAX, safe_name

    tail = re.sub(r"[^a-z0-9_-]+", "-", str(suffix).lower()).strip("-_")[:PUBLISHER_CHARS].strip("-_")
    if not tail:
        return ""
    head = base[: max(0, NAME_MAX - len(tail) - 1)].rstrip("-_")
    return safe_name(f"{head}-{tail}") if head else ""


def _choose_name(item: dict[str, Any], taken: set[str], same: Callable[[dict[str, Any]], str]) -> str:
    """The name the add door is given: the stored extension's own name when
    it already runs this same server (the door then says "already added"),
    else the list's short name, else that with its publisher, else numbered
    (``-2``, ``-3``…, each cut to fit); never a name the Directory or another
    extension already uses."""
    from ..mcp.import_config import safe_name

    existing = same(item)
    if existing:
        return existing
    base = safe_name(item["tail"]) or safe_name(item["name"]) or "extension"
    if _fold(base) not in taken:
        return base
    if item.get("publisher"):
        name = _suffixed(base, item["publisher"])
        if name and _fold(name) not in taken:
            return name
    for n in range(2, NUMBERED_MAX):
        name = _suffixed(base, str(n))
        if name and _fold(name) not in taken:
            return name
    return ""


def _add_text(name: str, entry: dict[str, Any], secret: Iterable[str] = ()) -> str:
    """The text the add door reads, in the shape a README's config has. Each
    name the list marks secret is listed as a password the way VS Code's
    config does (``"inputs": [{"id": …, "password": true}]``), so the door
    shows its box as a password and keeps what is typed in the vault, whatever
    the setting, header or argument is called."""
    block: dict[str, Any] = {}
    marked = [n for n in dict.fromkeys(secret) if n]
    if marked:
        block["inputs"] = [{"type": "promptString", "id": n, "password": True} for n in marked]
    block["mcpServers"] = {name: entry}
    return json.dumps(block, indent=2, ensure_ascii=True)


def _read_as(text: str, name: str, item: dict[str, Any]) -> Any:
    """The add door's own reading of *text* when it is exactly this one
    extension, asks for exactly the names written in it, and marks as a
    password every name the list marks secret; else None (Iron Jarvis cannot
    add it safely as the list describes it)."""
    try:
        from ..mcp.import_config import parse_any

        specs = parse_any(text)
    except Exception:  # noqa: BLE001
        return None
    if len(specs) != 1 or specs[0].name != name:
        return None
    spec = specs[0]
    if item["runs"] == "hosted":
        same = spec.transport == item["entry"]["type"] and spec.url == item["url"]
    else:
        same = spec.transport == "stdio" and spec.command == item["entry"]["command"]
    if not same or set(spec.asks) != set(_written(item["entry"])):
        return None
    if not set(item["secret"]) <= set(spec.secret_asks):
        return None
    return spec


def _company(url: str) -> str:
    try:
        from ..mcp.sign_in import company_of

        return company_of(url)
    except Exception:  # noqa: BLE001
        return ""


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def finish(
    items: Iterable[dict[str, Any]],
    *,
    taken: Iterable[str] = (),
    same: Callable[[dict[str, Any]], str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """``(rows, left out)``: each kept item named for THIS install (*taken*:
    the names already in use, folded; *same*: the stored extension that runs
    the same server, by name) with the text the add door reads. An item whose
    text the door does not read as exactly itself (:func:`_read_as`) is left
    out (Iron Jarvis cannot add it safely as the list describes it).

    What a row says it asks for is read off the door's OWN reading of its
    text: ``needs`` are the names the door asks, in its order;
    ``secret_needs`` the ones it marks as a password (every one the list
    marks secret, or the row is left out, and any other it reads as a key);
    ``optional_needs`` the ones the
    list marks optional that the door lets the user leave empty (never an
    argument's: the door will not add without it)."""
    used = {_fold(t) for t in taken}
    same = same or (lambda _item: "")
    rows: list[dict[str, Any]] = []
    left_out = 0
    for item in items:
        name = _choose_name(item, used, same)
        text = _add_text(name, item["entry"], item["secret"]) if name else ""
        spec = _read_as(text, name, item) if name else None
        if spec is None:
            left_out += 1
            continue
        used.add(_fold(name))
        hosted = item["runs"] == "hosted"
        needs = list(spec.asks)
        must = {
            str(n)
            for fill in spec.fills
            if fill.get("where") == "arg"
            for n in dict(fill.get("names") or {}).values()
        }
        rows.append(
            {
                "id": item["id"],
                "name": item["name"],
                "about": item["about"],
                "about_left_out": item["about_left_out"],
                "about_why": item["about_why"],
                "version": item["version"],
                "runs": item["runs"],
                "host": _host(item["url"]) if hosted else "",
                "company": _company(item["url"]) if hosted else "",
                "program": "" if hosted else item["package"],
                "needs": needs,
                "secret_needs": [n for n in needs if n in spec.secret_asks],
                "optional_needs": [n for n in needs if n in item["optional"] and n not in must],
                "add_name": name,
                "add_text": text,
            }
        )
    return rows, left_out


def _written(entry: dict[str, Any]) -> list[str]:
    """Every placeholder name written into *entry* (never a value), in
    order: what the door must ask for, no more and no less (:func:`_read_as`)."""
    out: list[str] = []
    pieces = [
        *entry.get("args", []),
        *dict(entry.get("env") or {}).values(),
        *dict(entry.get("headers") or {}).values(),
    ]
    for piece in pieces:
        for m in re.finditer(r"\$\{([^{}]+)\}", str(piece)):
            if m.group(1) not in out:
                out.append(m.group(1))
    return out


# --------------------------------------------------------------------------- #
# The search.
# --------------------------------------------------------------------------- #
_SEARCH_LOCK = threading.Lock()
_CACHE: "OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]]" = OrderedDict()


def _reset_for_tests() -> None:
    with _SEARCH_LOCK:
        _CACHE.clear()


def _get_json(url: str, deadline: float) -> tuple[int, dict[str, Any]]:
    """``(status, the JSON object answered)`` for one GET, through 45-a's one
    bounded fetch (the clock, the size, ``https`` only, the same origin)."""
    from ..mcp import sign_in

    return sign_in._fetch(
        "GET", url, allow_http=sign_in.is_loopback_url(url), deadline=deadline, purpose="public list"
    )


def search_url(words: str, cursor: str = "") -> str:
    """The address one search asks: the words, the page size, the latest
    versions only and the list's cursor. Nothing else."""
    query: dict[str, Any] = {"search": words, "limit": PAGE_SIZE, "version": "latest"}
    if cursor:
        query["cursor"] = cursor
    return f"{LIST_URL.rstrip('/')}{SEARCH_PATH}?{urlencode(query)}"


def _ask(words: str, cursor: str) -> dict[str, Any]:
    from ..mcp.sign_in import SignInError

    deadline = time.monotonic() + SEARCH_BUDGET_S
    try:
        status, data = _get_json(search_url(words, cursor), deadline)
    except SignInError as exc:
        # Its words are a sign-in's; the search says its own, and the
        # status goes to the log only.
        log.info("a search of the public list failed (status %s)", exc.status)
        if exc.status == 504:
            raise PublicListError(TOOK_TOO_LONG, 504) from None
        raise PublicListError(UNREACHABLE, 502) from None
    except Exception as exc:  # noqa: BLE001 — said in plain words; the class goes to the log
        log.info("a search of the public list failed (%s)", type(exc).__name__)
        raise PublicListError(UNREACHABLE, 502) from None
    if status == 429:
        raise PublicListError(BUSY, 503)
    if status != 200:
        log.info("the public list answered %s", status)
        raise PublicListError(NOT_ANSWERED, 502)
    if not isinstance(data.get("servers"), list):
        raise PublicListError(UNREADABLE, 502)
    return data


def _read(data: dict[str, Any]) -> dict[str, Any]:
    """The answer as kept: its items (not yet named), how many were left out
    and how many of those the list itself withdrew, and the next cursor. An
    entry the answer repeats is shown once and not counted as left out."""
    items: list[dict[str, Any]] = []
    left_out = 0
    withdrawn = 0
    seen: set[str] = set()
    for raw in data["servers"][:ITEMS_MAX]:
        item = _item(raw)
        if isinstance(item, str):
            left_out += 1
            withdrawn += item == LEFT_WITHDRAWN
            continue
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    return {
        "items": items,
        "left_out": left_out,
        "left_out_withdrawn": withdrawn,
        "next": clean_cursor(meta.get("nextCursor")),
    }


def search(
    words: Any,
    cursor: Any = "",
    *,
    taken: Iterable[str] = (),
    same: Callable[[dict[str, Any]], str] | None = None,
) -> dict[str, Any]:
    """Search the public list for *words* (the list's *cursor* for a next
    page). Answers ``{words, results, next, left_out, left_out_withdrawn,
    sent_to}`` (``left_out_withdrawn``: those of ``left_out`` the list marks
    as removed or no longer recommended); raises :class:`PublicListError` in
    plain words. BLOCKING and bounded: call it off the event loop. One search
    at a time; an answer is reused for :data:`CACHE_TTL_S`."""
    text = clean_words(words)
    after = clean_cursor(cursor)
    out: dict[str, Any] = {
        "words": text,
        "results": [],
        "next": "",
        "left_out": 0,
        "left_out_withdrawn": 0,
        "sent_to": _host(LIST_URL),
    }
    if not text:
        return out
    key = (text.casefold(), after)
    if not _SEARCH_LOCK.acquire(timeout=WAIT_S):
        raise PublicListError(STILL_SEARCHING, 503)
    try:
        now = _clock()
        kept = _CACHE.get(key)
        if kept is not None and now - kept[0] < CACHE_TTL_S:
            answer = kept[1]
        else:
            answer = _read(_ask(text, after))
            _CACHE[key] = (now, answer)
            _CACHE.move_to_end(key)
            for old in [k for k, (at, _a) in _CACHE.items() if now - at >= CACHE_TTL_S]:
                _CACHE.pop(old, None)
            while len(_CACHE) > CACHE_MAX:
                _CACHE.popitem(last=False)
    finally:
        _SEARCH_LOCK.release()
    rows, unnamed = finish(answer["items"], taken=taken, same=same)
    log.info("searched the public list: %d shown, %d left out", len(rows), answer["left_out"] + unnamed)
    out.update(
        results=rows,
        next=answer["next"],
        left_out=answer["left_out"] + unnamed,
        left_out_withdrawn=answer["left_out_withdrawn"],
    )
    return out
