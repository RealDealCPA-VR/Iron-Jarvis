"""The plug-in contract, version 1: what a ``plugin.json`` may say, and the
fixed codes it is refused with.

THE WORDS. On screen, anything the user added from outside (an app, a repo,
an artifact) is a PLUG-IN. In the code it is a ``kit``, because ``pack`` here
already means one extension. A plug-in is a folder with one ``plugin.json``
that lists its PARTS, each of a kind Iron Jarvis already has.

WHY IT IS WRITTEN THIS WAY. The same manifest must get the same answer from
any implementation (this one, or one in another language). So:

* The answer is a list of ``(code, where)`` pairs. ``code`` is one of
  :data:`REFUSALS`; ``where`` is a JSON Pointer (RFC 6901) into the manifest.
  The English ``detail`` is for a log line and is NOT part of the contract.
* Every limit and pattern is a module constant, and the JSON files under
  ``contracts/kit/v1/`` are generated from those constants
  (``scripts/gen_kit_contract.py``). A limit is never typed twice.
* ``contracts/kit/v1/fixtures.json`` is written by hand: each example names
  the answer it must get. ``tests/test_kits_contract_p0.py`` holds this
  implementation to every one of them.
* Nothing here is coerced. An unknown kind, an unknown key and a wrong type
  are refused, never guessed at (the rule a workflow's unknown step kind
  already follows, ``workflows/engine.UnknownStepKind``).

THE TRUST RULES THE CONTRACT ITSELF KEEPS (each has an example that must be
refused, and each goes red when its check is taken out):

* A PLUG-IN NEVER WIDENS. A key that would grant a permission, trust a tool
  or stop a question (:data:`GRANT_KEYS`) is ``grants_refused`` wherever it
  is written.
* A PLUG-IN HOLDS NO SECRET. A key that would carry one (:data:`SECRET_KEYS`)
  is ``secret_refused``. It may SAY who holds its logins (``logins``), never
  hold one.
* A PLUG-IN STAYS IN ITS OWN FOLDER. A part's path is relative,
  forward-slash, with no ``..``, no drive, and no name Windows keeps for a
  device.
* WHAT WAS APPROVED IS WHAT RUNS. A plug-in from GitHub names one full
  commit, and one from a single file names that file's fingerprint
  (``not_pinned`` otherwise).
* WHAT IT MAY REACH IS WRITTEN DOWN, NARROWLY. ``reach`` names whole host
  names, never "everywhere" (``bad_place``); with no ``reach`` a plug-in is
  shut in and has no network. A page of its own is on this PC only
  (``bad_address``).

Pure: no file is opened, nothing is imported from the rest of Iron Jarvis.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterable

#: The contract's version. A manifest states the one it was written for; a
#: host refuses one it does not implement (``contract_unsupported``).
CONTRACT = 1

#: What a plug-in may hold, in the order a host adds them: words first, then
#: what runs a program, then what is shown. ``program`` is a program on this
#: PC that Jarvis may use (the part NAMES it; the user is still asked).
#: ``screen`` is a saved page shown in a sealed frame.
KINDS: tuple[str, ...] = (
    "skill", "workflow", "agent", "tool", "web_service", "memory_base",
    "program", "extension", "screen",
)

#: A skill is a FOLDER (it holds ``SKILL.md``); every other kind is one file.
FOLDER_KINDS: frozenset[str] = frozenset({"skill"})
FILE_SUFFIX = ".json"
#: The kinds whose one file is not ``FILE_SUFFIX``.
KIND_SUFFIX: dict[str, str] = {"screen": ".html"}

#: Where a plug-in came from. ``app`` is a service or a program, named by its
#: address or its name.
SOURCE_KINDS: tuple[str, ...] = ("github", "folder", "file", "app")
#: Where it runs: shut in with only its own folder, or on this PC as the user.
REACH_PC: tuple[str, ...] = ("sealed", "this_pc")
#: Who holds what it signs in with: nobody, Iron Jarvis's vault, or itself.
LOGINS: tuple[str, ...] = ("none", "vault", "own")

#: Where an installed thing came from (:mod:`.inventory`).
ORIGINS: tuple[str, ...] = (
    "came_with_app",  # shipped in Iron Jarvis
    "yours",          # the user made or added it
    "jarvis",         # Iron Jarvis made it (a run, a draft, a recording)
    "elsewhere",      # another tool's folder, or the web
    "plugin",         # a plug-in put it there (from P1)
    "not_recorded",   # its store keeps no author
)

# --- limits (each is in the generated schema; never typed twice) -----------
MANIFEST_MAX_BYTES = 262_144
UNITS_MAX = 200
NEEDS_MAX = 50
NAME_MAX = 80
DESCRIPTION_MAX = 400
PATH_MAX = 200
PATH_SEGMENTS_MAX = 8
ADDRESS_MAX = 300
PLACES_MAX = 20
OWN_PAGES_MAX = 5
PACKAGES_MAX = 100_000

ID_PATTERN = r"^[a-z][a-z0-9-]{2,39}$"
VERSION_PATTERN = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
#: One or two comparators, each an optional sign and a full version.
RANGE_PATTERN = (
    r"^(>=|<=|>|<|=)?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"( (>=|<=|>|<|=)?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))?$"
)
SEGMENT_PATTERN = r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$"
#: A program a plug-in needs on this PC is named bare: no path, no arguments.
PROGRAM_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$"
#: A GitHub project, and nothing else of the address: no sign-in, no branch.
GITHUB_PATTERN = r"^https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"
#: One full commit. A branch or a tag can move; a commit cannot.
COMMIT_PATTERN = r"^[0-9a-f]{40}$"
REVISION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$"
FINGERPRINT_PATTERN = r"^sha256:[0-9a-f]{64}$"
#: A whole host name in lower case: no scheme, no port, no path, no "*".
PLACE_PATTERN = (
    r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
#: A page the plug-in serves itself: this PC, by number, with a port.
OWN_PAGE_PATTERN = r"^http://127\.0\.0\.1:[1-9][0-9]{1,4}(/[A-Za-z0-9._~/-]*)?$"
#: A key a host must ignore, kept for a manifest's own notes.
EXTRA_PREFIX = "x-"

# The patterns are published as written (``^...$``). Here they are always
# applied with ``fullmatch``: in Python ``$`` also matches before a final
# newline, which would let "abc\n" through as an id.
_ID_RX = re.compile(ID_PATTERN)
_VERSION_RX = re.compile(VERSION_PATTERN)
_RANGE_RX = re.compile(RANGE_PATTERN)
_SEGMENT_RX = re.compile(SEGMENT_PATTERN)
_PROGRAM_RX = re.compile(PROGRAM_PATTERN)
_GITHUB_RX = re.compile(GITHUB_PATTERN)
_COMMIT_RX = re.compile(COMMIT_PATTERN)
_REVISION_RX = re.compile(REVISION_PATTERN)
_FINGERPRINT_RX = re.compile(FINGERPRINT_PATTERN)
_PLACE_RX = re.compile(PLACE_PATTERN)
_OWN_PAGE_RX = re.compile(OWN_PAGE_PATTERN)
_OWN_PAGE_PORT_RX = re.compile(r"^http://127\.0\.0\.1:([1-9][0-9]{1,4})(?:/[A-Za-z0-9._~/-]*)?$")

def _default_control_ports() -> frozenset[int]:
    from ..core.http import CONTROL_PORTS

    return CONTROL_PORTS


def _reserved_own_page_ports() -> frozenset[int]:
    from ..core.http import reserved_control_ports

    return reserved_control_ports()


#: C14-A6: Loopback ports reserved by Iron Jarvis itself (daemon, dashboard,
#: Iron-Proxy) that a plug-in's ``own_page`` same-origin iframe must never target.
RESERVED_OWN_PAGE_PORTS: frozenset[int] = _default_control_ports()
_MANIFEST_RESERVED_OWN_PAGE_PORTS: frozenset[int] = RESERVED_OWN_PAGE_PORTS - frozenset({8765})


def valid_own_page_url(
    url: str,
    *,
    reserved_ports: Iterable[int] | None = None,
    extra_reserved_ports: Iterable[int] = (),
) -> bool:
    """True when ``url`` is a valid ``http://127.0.0.1:<port>/...`` plug-in
    own-page address with an unprivileged TCP port ``1024 <= port <= 65535``
    and not targeting Iron Jarvis's reserved loopback ports (8787, 8788, 8765,
    env overrides, or any caller-supplied ``extra_reserved_ports``)."""
    if not isinstance(url, str):
        return False
    m = _OWN_PAGE_PORT_RX.fullmatch(url)
    if m is None:
        return False
    port = int(m.group(1))
    if not (1024 <= port <= 65535):
        return False
    blocked = set(
        _reserved_own_page_ports() if reserved_ports is None else (int(p) for p in reserved_ports)
    )
    for extra in extra_reserved_ports or ():
        try:
            val = int(extra)
            if 1 <= val <= 65535:
                blocked.add(val)
        except (TypeError, ValueError):
            continue
    return port not in blocked

#: Names Windows keeps for devices: a file called this cannot be made there,
#: whatever its extension.
RESERVED_SEGMENTS: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{n}" for n in range(1, 10)}
    | {f"lpt{n}" for n in range(1, 10)}
)

#: Keys that would WIDEN what runs unasked. Compared lower-case with ``-``
#: read as ``_``. Refused at every level of the manifest.
GRANT_KEYS: frozenset[str] = frozenset(
    {
        "permission", "permissions", "permission_overrides", "allow", "always_allow",
        "auto_approve", "approval", "approval_mode", "trust", "trusted", "trust_all",
        "grants", "dont_ask",
    }
)
#: Keys that would CARRY a secret. Same comparison.
SECRET_KEYS: frozenset[str] = frozenset(
    {
        "secret", "secrets", "env_secrets", "arg_secrets", "header_secrets", "url_secret",
        "token", "api_key", "apikey", "password", "client_secret",
    }
)

TOP_KEYS: tuple[str, ...] = (
    "contract", "id", "name", "version", "description", "author",
    "source", "needs", "reach", "logins", "own_pages", "units",
)
TOP_REQUIRED: tuple[str, ...] = ("contract", "id", "name", "version", "units")
SOURCE_KEYS: tuple[str, ...] = ("kind", "address", "revision", "fingerprint")
SOURCE_REQUIRED: tuple[str, ...] = ("kind", "address")
NEEDS_KEYS: tuple[str, ...] = ("plugins", "programs", "packages")
NEED_KEYS: tuple[str, ...] = ("id", "version")
NEED_REQUIRED: tuple[str, ...] = ("id",)
PROGRAM_KEYS: tuple[str, ...] = ("name", "version")
PROGRAM_REQUIRED: tuple[str, ...] = ("name",)
PACKAGES_KEYS: tuple[str, ...] = ("count", "fingerprint")
PACKAGES_REQUIRED: tuple[str, ...] = ("count", "fingerprint")
REACH_KEYS: tuple[str, ...] = ("pc", "places")
REACH_REQUIRED: tuple[str, ...] = ("pc",)
OWN_PAGE_KEYS: tuple[str, ...] = ("name", "address")
OWN_PAGE_REQUIRED: tuple[str, ...] = ("address",)
UNIT_KEYS: tuple[str, ...] = ("kind", "path", "name")
UNIT_REQUIRED: tuple[str, ...] = ("kind", "path")

#: Every refusal code, with what it means. The CODE is the contract; the
#: sentence is for people reading the contract file.
REFUSALS: dict[str, str] = {
    "too_large": "The manifest is larger than the limit.",
    "not_json": "The manifest is not UTF-8 JSON.",
    "duplicate_key": "An object names the same key twice.",
    "not_an_object": "The manifest, or a part that must be an object, is not one.",
    "missing": "A key the contract requires is absent.",
    "wrong_type": "A value is not the type the contract names.",
    "unknown_key": "A key the contract does not have (and that does not start with x-).",
    "grants_refused": "A key that would grant a permission, trust a tool or stop a question.",
    "secret_refused": "A key that would carry a secret.",
    "contract_unsupported": "The manifest was written for a contract this host does not implement.",
    "empty": "A text or a list that must hold something holds nothing.",
    "too_long": "A text or a list is longer than its limit.",
    "bad_id": "An id that is not 3 to 40 of a-z, 0-9 and -, starting with a letter.",
    "bad_version": "A version that is not MAJOR.MINOR.PATCH in digits.",
    "bad_range": "A version range that is not one or two comparators.",
    "bad_program": "A program that is not a bare program name.",
    "bad_path": "A path that is absolute, leaves the plug-in's folder, or cannot exist on every PC.",
    "unknown_kind": "A part of a kind the contract does not have.",
    "duplicate_unit": "The same part is listed twice.",
    "duplicate_need": "The same plug-in, or the same program, is needed twice.",
    "needs_itself": "A plug-in that needs itself.",
    "unknown_value": "A value that is not one of the values the contract lists for that key.",
    "not_pinned": "A source that does not name exactly what was approved: a full commit, or a file's fingerprint.",
    "bad_address": "An address that is not a GitHub project, or a page that is not on this PC.",
    "bad_revision": "A revision that is not a plain version name.",
    "bad_fingerprint": "A fingerprint that is not sha256: and 64 lower-case hex digits.",
    "bad_number": "A count that is negative or over its limit.",
    "bad_place": "A place that is not one whole host name in lower case.",
}


@dataclass(frozen=True)
class Refusal:
    """One reason a manifest is refused. ``code`` and ``where`` are the
    contract; ``detail`` is a log line."""

    code: str
    where: str
    detail: str = ""

    def as_pair(self) -> dict[str, str]:
        return {"code": self.code, "where": self.where}


def pointer(*parts: Any) -> str:
    """A JSON Pointer (RFC 6901) from its parts; no parts is the root, ``""``."""
    out = ""
    for part in parts:
        out += "/" + str(part).replace("~", "~0").replace("/", "~1")
    return out


def _norm_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def _is_text(value: Any) -> bool:
    return isinstance(value, str)


def _is_int(value: Any) -> bool:
    # JSON has one number type; ``true`` is not a number here.
    return isinstance(value, int) and not isinstance(value, bool)


class _DuplicateKey(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKey(key)
        out[key] = value
    return out


def _no_constants(name: str) -> Any:
    raise ValueError(name)  # NaN, Infinity: not JSON


def parse_manifest(raw: "bytes | str") -> "tuple[Any, list[Refusal]]":
    """Read a manifest's text. Returns ``(value, [])`` or ``(None, [one
    refusal])``. Strict on purpose, because two languages' lenient readers
    never agree: UTF-8 with no byte-order mark, no key named twice in one
    object, no NaN or Infinity. The size limit counts UTF-8 bytes."""
    data = raw.encode("utf-8", "surrogatepass") if isinstance(raw, str) else bytes(raw)
    if len(data) > MANIFEST_MAX_BYTES:
        return None, [Refusal("too_large", "", f"{len(data)} bytes, limit {MANIFEST_MAX_BYTES}")]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, [Refusal("not_json", "", "not UTF-8")]
    try:
        value = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except _DuplicateKey as exc:
        return None, [Refusal("duplicate_key", "", f"key {exc.args[0]!r}")]
    except (ValueError, RecursionError):
        return None, [Refusal("not_json", "", "not JSON")]
    return value, []


def _check_keys(
    obj: dict[str, Any],
    known: tuple[str, ...],
    required: tuple[str, ...],
    at: tuple[Any, ...],
    out: list[Refusal],
) -> None:
    """The key rules every object of the manifest shares. A key that would
    widen or carry a secret is named as that, never as merely unknown."""
    for key in obj:
        if not isinstance(key, str):  # not reachable from JSON; a caller's dict
            out.append(Refusal("wrong_type", pointer(*at), "a key that is not text"))
            continue
        if key in known or key.startswith(EXTRA_PREFIX):
            continue
        norm = _norm_key(key)
        if norm in GRANT_KEYS:
            out.append(Refusal("grants_refused", pointer(*at, key), "a plug-in never widens"))
        elif norm in SECRET_KEYS:
            out.append(Refusal("secret_refused", pointer(*at, key), "a plug-in holds no secret"))
        else:
            out.append(Refusal("unknown_key", pointer(*at, key)))
    for key in required:
        if key not in obj:
            out.append(Refusal("missing", pointer(*at, key)))


def _check_text(
    value: Any, limit: int, at: tuple[Any, ...], out: list[Refusal], *, may_be_empty: bool = False
) -> bool:
    """A bounded text. True when it is one (so a caller may look closer)."""
    if not _is_text(value):
        out.append(Refusal("wrong_type", pointer(*at), "text expected"))
        return False
    if not may_be_empty and not value.strip():
        out.append(Refusal("empty", pointer(*at)))
        return False
    if len(value) > limit:
        out.append(Refusal("too_long", pointer(*at), f"limit {limit}"))
        return False
    return True


def path_refusal(kind: str, path: str) -> str:
    """Why ``path`` cannot be a part's path, or "" when it can. Split out so
    a host checks the SAME rule again right before it opens the file."""
    if not path or len(path) > PATH_MAX:
        return "empty or too long"
    segments = path.split("/")
    if len(segments) > PATH_SEGMENTS_MAX:
        return "too deep"
    for segment in segments:
        # The one pattern does most of the work: it refuses an empty part (a
        # leading, trailing or doubled slash), ".", "..", a hidden name, a
        # backslash, a drive's colon and anything outside A-Z a-z 0-9 . _ -
        if not _SEGMENT_RX.fullmatch(segment):
            return "a part that is empty, starts with a dot, or has a character outside A-Z a-z 0-9 . _ -"
        if segment.endswith("."):
            return "a part that ends with a dot"
        if segment.split(".", 1)[0].lower() in RESERVED_SEGMENTS:
            return "a name Windows keeps for a device"
    last = segments[-1].lower()
    if kind in FOLDER_KINDS and last.endswith(FILE_SUFFIX):
        return "a skill is a folder"
    suffix = KIND_SUFFIX.get(kind, FILE_SUFFIX)
    if kind in KINDS and kind not in FOLDER_KINDS and not last.endswith(suffix):
        return f"this kind is one {suffix} file"
    return ""


def _check_choice(
    value: Any, choices: tuple[str, ...], at: tuple[Any, ...], out: list[Refusal]
) -> bool:
    """A text that must be one of ``choices``. True when it is."""
    if not _is_text(value):
        out.append(Refusal("wrong_type", pointer(*at), "text expected"))
        return False
    if value not in choices:
        out.append(Refusal("unknown_value", pointer(*at)))
        return False
    return True


def _check_fingerprint(value: Any, at: tuple[Any, ...], out: list[Refusal]) -> None:
    if not _is_text(value):
        out.append(Refusal("wrong_type", pointer(*at), "text expected"))
    elif not _FINGERPRINT_RX.fullmatch(value):
        out.append(Refusal("bad_fingerprint", pointer(*at)))


def _check_source(source: Any, out: list[Refusal]) -> None:
    """Where the plug-in came from and exactly what was approved."""
    at: tuple[Any, ...] = ("source",)
    if not isinstance(source, dict):
        out.append(Refusal("not_an_object", pointer(*at)))
        return
    _check_keys(source, SOURCE_KEYS, SOURCE_REQUIRED, at, out)
    kind = source.get("kind")
    kind_ok = "kind" in source and _check_choice(kind, SOURCE_KINDS, (*at, "kind"), out)
    if "address" in source:
        address = source["address"]
        if _check_text(address, ADDRESS_MAX, (*at, "address"), out):
            if kind_ok and kind == "github" and not _GITHUB_RX.fullmatch(address):
                out.append(Refusal("bad_address", pointer(*at, "address")))
    if "revision" in source:
        revision = source["revision"]
        if not _is_text(revision):
            out.append(Refusal("wrong_type", pointer(*at, "revision"), "text expected"))
        elif kind_ok and kind == "github":
            # A branch or a tag can be moved after the yes; a commit cannot.
            if not _COMMIT_RX.fullmatch(revision):
                out.append(Refusal("not_pinned", pointer(*at, "revision")))
        elif not _REVISION_RX.fullmatch(revision):
            out.append(Refusal("bad_revision", pointer(*at, "revision")))
    elif kind_ok and kind == "github":
        out.append(Refusal("not_pinned", pointer(*at), "a full commit is required"))
    if "fingerprint" in source:
        _check_fingerprint(source["fingerprint"], (*at, "fingerprint"), out)
    elif kind_ok and kind == "file":
        out.append(Refusal("not_pinned", pointer(*at), "the file's fingerprint is required"))


def _check_reach(reach: Any, out: list[Refusal]) -> None:
    """What the plug-in may reach. No ``reach`` at all means shut in, with no
    network: the narrowest answer is the one nobody had to write."""
    at: tuple[Any, ...] = ("reach",)
    if not isinstance(reach, dict):
        out.append(Refusal("not_an_object", pointer(*at)))
        return
    _check_keys(reach, REACH_KEYS, REACH_REQUIRED, at, out)
    if "pc" in reach:
        _check_choice(reach["pc"], REACH_PC, (*at, "pc"), out)
    if "places" in reach:
        places = reach["places"]
        here = (*at, "places")
        if not isinstance(places, list):
            out.append(Refusal("wrong_type", pointer(*here), "a list expected"))
        elif len(places) > PLACES_MAX:
            out.append(Refusal("too_long", pointer(*here), f"limit {PLACES_MAX}"))
        else:
            for index, place in enumerate(places):
                if not _is_text(place):
                    out.append(Refusal("wrong_type", pointer(*here, index), "text expected"))
                elif not _PLACE_RX.fullmatch(place):
                    out.append(Refusal("bad_place", pointer(*here, index)))


def _check_own_pages(pages: Any, out: list[Refusal]) -> None:
    """Pages the plug-in serves itself. Each is on this PC, so a frame that
    shows one can be allowed to reach that address and nothing else."""
    at: tuple[Any, ...] = ("own_pages",)
    if not isinstance(pages, list):
        out.append(Refusal("wrong_type", pointer(*at), "a list expected"))
        return
    if len(pages) > OWN_PAGES_MAX:
        out.append(Refusal("too_long", pointer(*at), f"limit {OWN_PAGES_MAX}"))
        return
    for index, page in enumerate(pages):
        here = (*at, index)
        if not isinstance(page, dict):
            out.append(Refusal("not_an_object", pointer(*here)))
            continue
        _check_keys(page, OWN_PAGE_KEYS, OWN_PAGE_REQUIRED, here, out)
        if "name" in page:
            _check_text(page["name"], NAME_MAX, (*here, "name"), out)
        if "address" in page:
            address = page["address"]
            if not _is_text(address):
                out.append(Refusal("wrong_type", pointer(*here, "address"), "text expected"))
            elif not valid_own_page_url(address, reserved_ports=_MANIFEST_RESERVED_OWN_PAGE_PORTS):
                out.append(Refusal("bad_address", pointer(*here, "address")))


def _check_units(units: Any, out: list[Refusal]) -> None:
    at: tuple[Any, ...] = ("units",)
    if not isinstance(units, list):
        out.append(Refusal("wrong_type", pointer(*at), "a list expected"))
        return
    if not units:
        out.append(Refusal("empty", pointer(*at)))
        return
    if len(units) > UNITS_MAX:
        out.append(Refusal("too_long", pointer(*at), f"limit {UNITS_MAX}"))
        return
    seen: set[str] = set()
    for index, unit in enumerate(units):
        here = (*at, index)
        if not isinstance(unit, dict):
            out.append(Refusal("not_an_object", pointer(*here)))
            continue
        _check_keys(unit, UNIT_KEYS, UNIT_REQUIRED, here, out)
        kind = unit.get("kind")
        kind_ok = False
        if "kind" in unit:
            if not _is_text(kind):
                out.append(Refusal("wrong_type", pointer(*here, "kind"), "text expected"))
            elif kind not in KINDS:
                out.append(Refusal("unknown_kind", pointer(*here, "kind")))
            else:
                kind_ok = True
        if "path" in unit:
            path = unit["path"]
            if not _is_text(path):
                out.append(Refusal("wrong_type", pointer(*here, "path"), "text expected"))
            else:
                # An unknown kind's path is still held to the folder rule.
                why = path_refusal(kind if kind_ok else "", path)
                if why:
                    out.append(Refusal("bad_path", pointer(*here, "path"), why))
                else:
                    # One file is one part, whatever kind each line calls it.
                    # Two PCs disagree on letter case in file names, so the
                    # same path in another case is the same file.
                    mark = path.lower()
                    if mark in seen:
                        out.append(Refusal("duplicate_unit", pointer(*here)))
                    seen.add(mark)
        if "name" in unit:
            _check_text(unit["name"], NAME_MAX, (*here, "name"), out)


def _check_needs(needs: Any, own_id: Any, out: list[Refusal]) -> None:
    at: tuple[Any, ...] = ("needs",)
    if not isinstance(needs, dict):
        out.append(Refusal("not_an_object", pointer(*at)))
        return
    _check_keys(needs, NEEDS_KEYS, (), at, out)
    if "plugins" in needs:
        packs = needs["plugins"]
        here = (*at, "plugins")
        if not isinstance(packs, list):
            out.append(Refusal("wrong_type", pointer(*here), "a list expected"))
        elif len(packs) > NEEDS_MAX:
            out.append(Refusal("too_long", pointer(*here), f"limit {NEEDS_MAX}"))
        else:
            seen: set[str] = set()
            for index, need in enumerate(packs):
                spot = (*here, index)
                if not isinstance(need, dict):
                    out.append(Refusal("not_an_object", pointer(*spot)))
                    continue
                _check_keys(need, NEED_KEYS, NEED_REQUIRED, spot, out)
                if "id" in need:
                    need_id = need["id"]
                    if not _is_text(need_id):
                        out.append(Refusal("wrong_type", pointer(*spot, "id"), "text expected"))
                    elif not _ID_RX.fullmatch(need_id):
                        out.append(Refusal("bad_id", pointer(*spot, "id")))
                    else:
                        if need_id == own_id:
                            out.append(Refusal("needs_itself", pointer(*spot, "id")))
                        if need_id in seen:
                            out.append(Refusal("duplicate_need", pointer(*spot)))
                        seen.add(need_id)
                if "version" in need:
                    wanted = need["version"]
                    if not _is_text(wanted):
                        out.append(Refusal("wrong_type", pointer(*spot, "version"), "text expected"))
                    elif not _RANGE_RX.fullmatch(wanted):
                        out.append(Refusal("bad_range", pointer(*spot, "version")))
    if "programs" in needs:
        programs = needs["programs"]
        here = (*at, "programs")
        if not isinstance(programs, list):
            out.append(Refusal("wrong_type", pointer(*here), "a list expected"))
        elif len(programs) > NEEDS_MAX:
            out.append(Refusal("too_long", pointer(*here), f"limit {NEEDS_MAX}"))
        else:
            named: set[str] = set()
            for index, program in enumerate(programs):
                spot = (*here, index)
                if not isinstance(program, dict):
                    out.append(Refusal("not_an_object", pointer(*spot)))
                    continue
                _check_keys(program, PROGRAM_KEYS, PROGRAM_REQUIRED, spot, out)
                if "name" in program:
                    name = program["name"]
                    if not _is_text(name):
                        out.append(Refusal("wrong_type", pointer(*spot, "name"), "text expected"))
                    elif not _PROGRAM_RX.fullmatch(name):
                        out.append(Refusal("bad_program", pointer(*spot, "name")))
                    else:
                        # Program names differ by letter case on some PCs only.
                        if name.lower() in named:
                            out.append(Refusal("duplicate_need", pointer(*spot)))
                        named.add(name.lower())
                if "version" in program:
                    asked = program["version"]
                    if not _is_text(asked):
                        out.append(Refusal("wrong_type", pointer(*spot, "version"), "text expected"))
                    elif not _RANGE_RX.fullmatch(asked):
                        out.append(Refusal("bad_range", pointer(*spot, "version")))
    if "packages" in needs:
        # What it installs from strangers: how many, and the fingerprint of
        # the pinned list, so the card can count them and a host can tell
        # when the list changed after the yes.
        packages = needs["packages"]
        here = (*at, "packages")
        if not isinstance(packages, dict):
            out.append(Refusal("not_an_object", pointer(*here)))
        else:
            _check_keys(packages, PACKAGES_KEYS, PACKAGES_REQUIRED, here, out)
            if "count" in packages:
                count = packages["count"]
                if not _is_int(count):
                    out.append(Refusal("wrong_type", pointer(*here, "count"), "a whole number expected"))
                elif not 0 <= count <= PACKAGES_MAX:
                    out.append(Refusal("bad_number", pointer(*here, "count")))
            if "fingerprint" in packages:
                _check_fingerprint(packages["fingerprint"], (*here, "fingerprint"), out)


def validate_manifest(manifest: Any) -> list[Refusal]:
    """Every reason ``manifest`` (already parsed) is refused; ``[]`` means it
    is a version-1 plug-in manifest. Reports ALL it finds, sorted by
    ``where`` then ``code``, so two implementations can be compared line for
    line.

    This says the manifest is well formed. It does not open the plug-in's
    files, and it is not consent: a host still shows the user every part
    before it adds one."""
    if not isinstance(manifest, dict):
        return [Refusal("not_an_object", "")]
    out: list[Refusal] = []
    _check_keys(manifest, TOP_KEYS, TOP_REQUIRED, (), out)

    if "contract" in manifest:
        stated = manifest["contract"]
        if not _is_int(stated):
            out.append(Refusal("wrong_type", pointer("contract"), "a whole number expected"))
        elif stated != CONTRACT:
            out.append(Refusal("contract_unsupported", pointer("contract"), f"this host: {CONTRACT}"))
    if "id" in manifest:
        own = manifest["id"]
        if not _is_text(own):
            out.append(Refusal("wrong_type", pointer("id"), "text expected"))
        elif not _ID_RX.fullmatch(own):
            out.append(Refusal("bad_id", pointer("id")))
    if "name" in manifest:
        _check_text(manifest["name"], NAME_MAX, ("name",), out)
    if "version" in manifest:
        version = manifest["version"]
        if not _is_text(version):
            out.append(Refusal("wrong_type", pointer("version"), "text expected"))
        elif not _VERSION_RX.fullmatch(version):
            out.append(Refusal("bad_version", pointer("version")))
    if "description" in manifest:
        _check_text(manifest["description"], DESCRIPTION_MAX, ("description",), out, may_be_empty=True)
    if "author" in manifest:
        _check_text(manifest["author"], NAME_MAX, ("author",), out, may_be_empty=True)
    if "source" in manifest:
        _check_source(manifest["source"], out)
    if "needs" in manifest:
        _check_needs(manifest["needs"], manifest.get("id"), out)
    if "reach" in manifest:
        _check_reach(manifest["reach"], out)
    if "logins" in manifest:
        _check_choice(manifest["logins"], LOGINS, ("logins",), out)
    if "own_pages" in manifest:
        _check_own_pages(manifest["own_pages"], out)
    if "units" in manifest:
        _check_units(manifest["units"], out)

    return sorted(out, key=lambda r: (r.where, r.code))


# --------------------------------------------------------------------------- #
# The published files (``contracts/kit/v1/``), built from the constants above.
# --------------------------------------------------------------------------- #
_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def _extras() -> dict[str, Any]:
    return {f"^{re.escape(EXTRA_PREFIX)}": {}}


def manifest_schema() -> dict[str, Any]:
    """``plugin.json`` as JSON Schema. The schema says what is well formed;
    the refusal CODES, and the rules a schema cannot say (a part listed
    twice, a plug-in that needs itself, a device name in a path, a GitHub
    source with no commit), are in the fixtures."""
    version = {"type": "string", "pattern": VERSION_PATTERN}
    ident = {"type": "string", "pattern": ID_PATTERN}
    fingerprint = {"type": "string", "pattern": FINGERPRINT_PATTERN}
    schema = _manifest_schema(version, ident, fingerprint)
    # Published in the contract's own key order, whatever order it is built in.
    schema["properties"] = {key: schema["properties"][key] for key in TOP_KEYS}
    return schema


def _manifest_schema(version: dict[str, Any], ident: dict[str, Any], fingerprint: dict[str, Any]) -> dict[str, Any]:
    return {
        "$schema": _SCHEMA_DIALECT,
        "$id": f"https://ironjarvis.invalid/contracts/kit/v{CONTRACT}/manifest.schema.json",
        # No on-screen word here: "plug-in" is still a retired word in
        # VOCABULARY.md until P1 changes that row (the retired-word test reads
        # every "title").
        "title": "plugin.json: the manifest of something added to Iron Jarvis",
        "type": "object",
        "required": list(TOP_REQUIRED),
        "additionalProperties": False,
        "patternProperties": _extras(),
        "properties": {
            "contract": {"const": CONTRACT},
            "id": ident,
            "name": {"type": "string", "minLength": 1, "maxLength": NAME_MAX},
            "version": version,
            "description": {"type": "string", "maxLength": DESCRIPTION_MAX},
            "author": {"type": "string", "maxLength": NAME_MAX},
            "source": {
                "type": "object",
                "required": list(SOURCE_REQUIRED),
                "additionalProperties": False,
                "patternProperties": _extras(),
                "properties": {
                    "kind": {"enum": list(SOURCE_KINDS)},
                    "address": {"type": "string", "minLength": 1, "maxLength": ADDRESS_MAX},
                    "revision": {"type": "string", "pattern": REVISION_PATTERN},
                    "fingerprint": fingerprint,
                },
            },
            "reach": {
                "type": "object",
                "required": list(REACH_REQUIRED),
                "additionalProperties": False,
                "patternProperties": _extras(),
                "properties": {
                    "pc": {"enum": list(REACH_PC)},
                    "places": {
                        "type": "array",
                        "maxItems": PLACES_MAX,
                        "items": {"type": "string", "pattern": PLACE_PATTERN},
                    },
                },
            },
            "logins": {"enum": list(LOGINS)},
            "own_pages": {
                "type": "array",
                "maxItems": OWN_PAGES_MAX,
                "items": {
                    "type": "object",
                    "required": list(OWN_PAGE_REQUIRED),
                    "additionalProperties": False,
                    "patternProperties": _extras(),
                    "properties": {
                        "name": {"type": "string", "minLength": 1, "maxLength": NAME_MAX},
                        "address": {"type": "string", "pattern": OWN_PAGE_PATTERN},
                    },
                },
            },
            "needs": {
                "type": "object",
                "additionalProperties": False,
                "patternProperties": _extras(),
                "properties": {
                    "plugins": {
                        "type": "array",
                        "maxItems": NEEDS_MAX,
                        "items": {
                            "type": "object",
                            "required": list(NEED_REQUIRED),
                            "additionalProperties": False,
                            "patternProperties": _extras(),
                            "properties": {
                                "id": ident,
                                "version": {"type": "string", "pattern": RANGE_PATTERN},
                            },
                        },
                    },
                    "programs": {
                        "type": "array",
                        "maxItems": NEEDS_MAX,
                        "items": {
                            "type": "object",
                            "required": list(PROGRAM_REQUIRED),
                            "additionalProperties": False,
                            "patternProperties": _extras(),
                            "properties": {
                                "name": {"type": "string", "pattern": PROGRAM_PATTERN},
                                "version": {"type": "string", "pattern": RANGE_PATTERN},
                            },
                        },
                    },
                    "packages": {
                        "type": "object",
                        "required": list(PACKAGES_REQUIRED),
                        "additionalProperties": False,
                        "patternProperties": _extras(),
                        "properties": {
                            "count": {"type": "integer", "minimum": 0, "maximum": PACKAGES_MAX},
                            "fingerprint": fingerprint,
                        },
                    },
                },
            },
            "units": {
                "type": "array",
                "minItems": 1,
                "maxItems": UNITS_MAX,
                "items": {
                    "type": "object",
                    "required": list(UNIT_REQUIRED),
                    "additionalProperties": False,
                    "patternProperties": _extras(),
                    "properties": {
                        "kind": {"enum": list(KINDS)},
                        "path": {"type": "string", "minLength": 1, "maxLength": PATH_MAX},
                        "name": {"type": "string", "minLength": 1, "maxLength": NAME_MAX},
                    },
                },
            },
        },
    }


def unit_schema() -> dict[str, Any]:
    """One installed thing, as :func:`iron_jarvis.kits.inventory.collect`
    lists it."""
    return {
        "$schema": _SCHEMA_DIALECT,
        "$id": f"https://ironjarvis.invalid/contracts/kit/v{CONTRACT}/unit.schema.json",
        "title": "One thing added to Iron Jarvis",
        "type": "object",
        "required": ["kind", "id", "name", "origin", "on", "removable", "plugin"],
        "additionalProperties": False,
        "properties": {
            "kind": {"enum": list(KINDS)},
            "id": {"type": "string", "minLength": 1},
            "name": {"type": "string"},
            "origin": {"enum": list(ORIGINS)},
            "on": {"type": "boolean"},
            "removable": {"type": "boolean"},
            "plugin": {"type": "string", "description": "The id of the plug-in that put it there, or empty."},
        },
    }


def rules_document() -> dict[str, Any]:
    """Everything a second implementation needs that a schema cannot hold."""
    return {
        "contract": CONTRACT,
        "kinds": list(KINDS),
        "folder_kinds": sorted(FOLDER_KINDS),
        "file_suffix": FILE_SUFFIX,
        "file_suffix_by_kind": dict(sorted(KIND_SUFFIX.items())),
        "origins": list(ORIGINS),
        "source_kinds": list(SOURCE_KINDS),
        "reach_pc": list(REACH_PC),
        "logins": list(LOGINS),
        "limits": {
            "manifest_max_bytes": MANIFEST_MAX_BYTES,
            "units_max": UNITS_MAX,
            "needs_max": NEEDS_MAX,
            "name_max": NAME_MAX,
            "description_max": DESCRIPTION_MAX,
            "path_max": PATH_MAX,
            "path_segments_max": PATH_SEGMENTS_MAX,
            "address_max": ADDRESS_MAX,
            "places_max": PLACES_MAX,
            "own_pages_max": OWN_PAGES_MAX,
            "packages_max": PACKAGES_MAX,
        },
        "patterns": {
            "id": ID_PATTERN,
            "version": VERSION_PATTERN,
            "range": RANGE_PATTERN,
            "path_segment": SEGMENT_PATTERN,
            "program": PROGRAM_PATTERN,
            "github": GITHUB_PATTERN,
            "commit": COMMIT_PATTERN,
            "revision": REVISION_PATTERN,
            "fingerprint": FINGERPRINT_PATTERN,
            "place": PLACE_PATTERN,
            "own_page": OWN_PAGE_PATTERN,
        },
        "extra_key_prefix": EXTRA_PREFIX,
        "key_comparison": "lower-case, with - read as _",
        "grant_keys": sorted(GRANT_KEYS),
        "secret_keys": sorted(SECRET_KEYS),
        "reserved_path_names": sorted(RESERVED_SEGMENTS),
        "answer": (
            "a list of {code, where}; where is a JSON Pointer (RFC 6901) into the manifest; "
            "sorted by where, then code, each compared as text by code point"
        ),
        "reading": (
            "UTF-8 with no byte-order mark; an object that names a key twice is duplicate_key; "
            "NaN and Infinity are not_json; the size limit counts bytes"
        ),
        "duplicate_unit": "two parts whose paths are equal after lower-casing, whatever their kinds",
        "duplicate_need": (
            "two needed plug-ins with the same id, or two needed programs whose names are equal "
            "after lower-casing; reported at the later one"
        ),
        "path": (
            "split on /; at most path_segments_max parts; every part matches path_segment in full, "
            "does not end with a dot, and its text before the first dot, lower-cased, is not in "
            "reserved_path_names; the last part ends (any letter case) with file_suffix_by_kind's "
            "entry for its kind, or file_suffix when it has none, for every kind but folder_kinds; "
            "for those it does not end with file_suffix"
        ),
        "source": (
            "kind github: address matches github in full (else bad_address), and revision is "
            "present and matches commit in full (else not_pinned, at /source when absent and at "
            "/source/revision when present); kind file: fingerprint is present (else not_pinned at "
            "/source); any other kind, and a kind that was itself refused: revision, when present, "
            "matches revision in full (else bad_revision). The github and file rules apply only when "
            "kind is exactly that value"
        ),
        "reach": (
            "absent means pc sealed and no places; places are whole lower-case host names; "
            "a host must never treat a missing place as allowed"
        ),
        "own_pages": "each address matches own_page in full (else bad_address)",
        "patterns_match": "the whole text (a final newline does not match)",
        "refusals": dict(sorted(REFUSALS.items())),
    }
