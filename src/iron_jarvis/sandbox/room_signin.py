"""NO SIGN-IN GOES INTO A SEALED ROOM (next leaps 29-e, R5.22; choice D-29.4
"Not yet": a coding tool's sign-in is not placed inside a room).

A room holds the PC's folders only by mounting them: its copy of the folder
(every kind, ``room.check_workspace``), the folders bubblewrap's room borrows
(``room_bwrap.borrowed``) and the system folders it shows whole
(``room_bwrap.SYSTEM_DIRS``). A sign-in reaches a room only if one of those
IS a sign-in folder or HOLDS one. :func:`places` lists them — where each of
the user's coding tools keeps its sign-in (``hosted.service.default_home``,
the same lookup the Code view reads conversations from, so an environment
variable that moves one moves it here too), Claude Code's account file, the
GitHub CLI's, the accounts Iron-Proxy keeps (its folder and each account's
own home it last reported) and Iron Jarvis's own keys (``<home>/secrets``) —
and every mount is checked against them:

* :func:`misfit` — "its copy of the folder holds Codex's sign-in, …" for a
  mount that is or holds one (``room.check_workspace`` raises it, so EVERY
  room's start — Docker's, Podman's, bubblewrap's, the small Linux's — and
  the shell's old Docker runner refuse it);
* :func:`held` — the one relation, used by ``room_bwrap.borrowed`` to drop a
  borrowed folder that is or holds one;
* :func:`in_system` — a sign-in inside a system folder bubblewrap's room
  shows whole: then that room is not available on this PC at all
  (``room._home_holds``), never a room that shows it.

The relation is "is or holds", never "lies inside": a mount below a sign-in
folder (a project kept under ``~/.claude/skills``) does not show the sign-in
files beside it. Paths are compared resolved and case-folded where the PC
folds case. BLOCKING (stats, an environment read); never raises.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: "{what} holds {sign_in}, …" — the start of the sentence a refusal says.
HOLDS = "{what} holds {sign_in}, and no sign-in goes into a sealed room"
#: A sign-in inside a system folder bubblewrap's room shows whole.
IN_SYSTEM = ("{sign_in} is inside {top}, which a sealed room made by bubblewrap shows whole to every command, "
             "and no sign-in goes into a sealed room")
#: The labels of the places (plain words; never a folder's engine name).
ACCOUNTS = "the sign-ins of your accounts"
ONE_ACCOUNT = "the sign-in of one of your accounts"
OWN_KEYS = "Iron Jarvis's own keys"
GITHUB = "the GitHub CLI's sign-in"


#: H-39 + C15-C5: ``\\?\C:\…``, ``\\.\C:\…``, ``\??\C:\…`` (this PC's own
#: drive written the long way) and ``\\?\UNC\…``, ``\\.\UNC\…``, ``\??\UNC\…``.
_DEVICE_PREFIX = re.compile(r"^(?:[\\/]{2}[?.]|[\\/]\?\?)[\\/](UNC[\\/])?", re.I)


#: H-40 part B (the H-39 validator): this PC's own drive through its admin
#: share, ``\\localhost\C$\…`` (also ``127.0.0.1``, ``::1``, lenient IPv4 /
#: IPv6-literal forms, and this PC's own name), is that drive.
_ADMIN_SHARE = re.compile(r"^[\\/]{2}([^\\/]+)[\\/]([A-Za-z])\$(?:[\\/]|$)")


def _this_pc(host: str) -> bool:
    import socket

    from ..core.fs_policy import _is_loopback_or_unspecified_host

    low = host.strip().strip("[]").casefold().rstrip(".")
    if not low:
        return False
    if _is_loopback_or_unspecified_host(low):
        return True
    own = str(os.environ.get("COMPUTERNAME") or "").strip().casefold().rstrip(".")
    if own and low == own:
        return True
    try:
        hn = socket.gethostname().strip().casefold().rstrip(".")
        if hn and low == hn:
            return True
    except OSError:
        pass
    return False


def _plain(text: str) -> str:
    """A Windows path without its long-way prefix (H-39: one spelling of a
    folder that ``realpath`` keeps as written), without NTFS ADS/trailing dots,
    and with this PC's admin share as its drive (H-40, C15-C5), so it compares
    with the same folder written plainly. Off Windows the text as written. PURE
    but for reading this PC's name."""
    if os.name != "nt":
        return text
    from ..core.fs_policy import _sanitize_win_path_str

    m = _DEVICE_PREFIX.match(text)
    if m:
        rest = text[m.end():]
        text = "\\\\" + rest if m.group(1) else rest
    share = _ADMIN_SHARE.match(text)
    if share and _this_pc(share.group(1)):
        text = f"{share.group(2)}:\\" + text[share.end():]
    return _sanitize_win_path_str(text)


def _norm(p: Any) -> str:
    """Where ``p`` really is (links and junctions followed: ``realpath``),
    written one way (``normpath``; case folded where the PC folds it:
    ``normcase``), without a long-way prefix (:func:`_plain`)."""
    return os.path.normcase(os.path.normpath(os.path.realpath(_plain(str(p)))))


def _contains(outer: Any, inner: Any) -> bool:
    """True when ``outer`` is ``inner`` or an ancestor directory of ``inner``."""
    try:
        if not str(outer or "").strip() or not str(inner or "").strip():
            return False
        a, b = _norm(outer), _norm(inner)
    except (OSError, ValueError):
        return False
    return a == b or b.startswith(a.rstrip(os.sep) + os.sep)


def is_or_holds(path: Any, place: Any) -> bool:
    """Is ``path`` the sign-in place itself, a folder above it, OR a subfolder
    inside it (C15-C5)? PURE but for resolving links."""
    try:
        if not str(path or "").strip() or not str(place or "").strip():
            return False
        a, b = _norm(path), _norm(place)
    except (OSError, ValueError):
        return False
    a_sep = a.rstrip(os.sep) + os.sep
    b_sep = b.rstrip(os.sep) + os.sep
    return a == b or b.startswith(a_sep) or a.startswith(b_sep)


def _gh_dir() -> str:
    env = os.environ.get("GH_CONFIG_DIR", "").strip()
    if env:
        return env
    if sys.platform == "win32":
        app = os.environ.get("AppData", "").strip()
        return os.path.join(app, "GitHub CLI") if app else ""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return os.path.join(xdg, "gh") if xdg else os.path.join(os.path.expanduser("~"), ".config", "gh")


def _proxy_dir() -> str:
    """Iron-Proxy's folder, as ``iron_proxy.service.data_dir`` reads it."""
    env = os.environ.get("IRON_PROXY_DATA_DIR", "").strip()
    return str(Path(env).expanduser()) if env else os.path.join(os.path.expanduser("~"), ".iron-proxy")


def _account_homes() -> list[str]:
    """Each account's own home Iron-Proxy last reported (its CACHED list —
    never a call)."""
    try:
        from ..iron_proxy.service import current

        svc = current()
        cache = svc.cached_accounts() if svc is not None and hasattr(svc, "cached_accounts") else None
        profiles = cache[0] if cache else []
    except Exception:  # noqa: BLE001 — no list: its folder still counts
        return []
    out: list[str] = []
    for p in profiles if isinstance(profiles, list) else []:
        cli = p.get("cli") if isinstance(p, dict) else None
        home = str(cli.get("home") or "").strip() if isinstance(cli, dict) else ""
        if home:
            out.append(home)
    return out


def places(app_home: Any = None) -> "list[tuple[str, str]]":
    """``(label, path)`` of every sign-in a room must never hold. Never
    raises (a lookup that fails leaves the others)."""
    out: list[tuple[str, str]] = []
    try:
        from ..hosted.service import HARNESSES, default_home
        from ..hosted.words import label

        for harness in HARNESSES:
            try:
                where = str(default_home(harness) or "").strip()
            except Exception:  # noqa: BLE001
                where = ""
            if where:
                out.append((f"{label(harness)}'s sign-in", where))
        out.append((f"{label('claude-code')}'s sign-in", os.path.join(os.path.expanduser("~"), ".claude.json")))
    except Exception:  # noqa: BLE001 — the other places still count
        log.warning("where the coding tools keep their sign-ins could not be read", exc_info=True)
    gh = _gh_dir()
    if gh:
        out.append((GITHUB, gh))
    out.append((ACCOUNTS, _proxy_dir()))
    out += [(ONE_ACCOUNT, h) for h in _account_homes()]
    home = str(app_home or "").strip()
    if not home:
        try:
            from .room import _APP_HOME, _STATUS_LOCK

            with _STATUS_LOCK:
                home = _APP_HOME["path"]
        except Exception:  # noqa: BLE001
            home = ""
    if home:
        for rel in (
            "secrets",
            "browser",
            "jarvis-browser",
            "hosted",
            "phone",
            "terminals-mcp",
            "backups",
            "undo",
            "shell-logs",
            "terminals-scrollback",
            "trash",
            "terminals.json",
            "phone_secure_address.json",
            "token.txt",
            "ironjarvis.db",
            "filesearch_cache.db",
            os.path.join("logs", "iron-proxy.log"),
        ):
            out.append((OWN_KEYS, os.path.join(home, rel)))
        parent_token = os.path.join(str(Path(home).parent), "token.txt")
        out.append((OWN_KEYS, parent_token))
    return out


def held(path: Any, app_home: Any = None, known: "list[tuple[str, str]] | None" = None) -> str:
    """The label of the first sign-in ``path`` is or holds, or "". ``known``:
    :func:`places` already read (one read for many paths)."""
    for name, place in (places(app_home) if known is None else known):
        if is_or_holds(path, place):
            return name
    return ""


def misfit(*pairs: "tuple[str, Any]", app_home: Any = None) -> str:
    """Why a mount cannot go into a room — ``pairs`` are ``(what, path)``
    ("its copy of the folder", …) — or "". Never raises."""
    known: "list[tuple[str, str]] | None" = None
    for what, path in pairs:
        if not str(path or "").strip():
            continue
        known = places(app_home) if known is None else known
        name = held(path, known=known)
        if name:
            return HOLDS.format(what=what, sign_in=name)
    return ""


def in_system(dirs: "tuple[str, ...] | list[str]", app_home: Any = None) -> str:
    """Why bubblewrap's room cannot be made here: a sign-in inside one of the
    system folders it shows whole (``dirs``), or "". Never raises."""
    for name, place in places(app_home):
        for top in dirs:
            if _contains(top, place):
                return IN_SYSTEM.format(sign_in=name[:1].upper() + name[1:], top=top)
    return ""


__all__ = ["HOLDS", "IN_SYSTEM", "held", "in_system", "is_or_holds", "misfit", "places"]
