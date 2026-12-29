"""The Jarvis browser: Iron Jarvis's own Edge with its own kept sign-ins (idea 07, 07-a).

User-facing name **Jarvis browser** (``VOCABULARY.md``); "Your browser" is the
user's own Chrome or Edge, reached through the add-on (``extension_backend``).
This backend is the second one :class:`~iron_jarvis.browser.service.BrowserService`
was written for, and it answers the same fourteen wire methods
(``browser/protocol.py``), so the fourteen browser tools, the risk door and the
approval cards are the SAME objects for both browsers; a tool picks the browser
from its ``browser`` argument (``"yours"``, the default, or ``"jarvis"``).

WHAT IT IS. Microsoft Edge (decision D-07.2: already on the PC, never a
download of another browser), started through the shared Edge host
(``browser/edge_host``: the driver adopted into a kill-on-close job before it
launches anything, killed as a tree) with ONE kept profile,
``<home>/jarvis-browser/profile`` (decision D-07.1: sign-ins live on this PC
only). That folder is a protected root (no file tool reads it), it is left out
of every backup, and nothing in it is ever sent to another computer.

WHEN IT RUNS. It is started when a task needs it (the first command) and
closed after :data:`IDLE_CLOSE_S` with no command (:meth:`ManagedBackend.close_if_idle`,
read through an injected clock). Nothing runs while it is closed; the idle
watcher exists only while Edge does. A status read and the card's view never
start it.

SIGNING IN. ``open_window`` closes the automated browser and starts the SAME
profile as a normal, visible Edge window with no automation attached to it, for
the user to sign in to sites themselves. While that window is open every
command is refused with :data:`WINDOW_OPEN` ("You have the Jarvis browser
open."), so an agent never acts in a window a person is using. No tool takes a
password; typing into a password or payment field is refused by the risk door
in words, as in Your browser.

PAGE CODE. Tab methods and pictures go to Playwright; the six page methods run
the add-on's OWN page code (``extensions/chrome/src/content/managed.ts``, built
from the same files as ``content.js`` into ``dist/managed-content.js``),
evaluated in an ISOLATED WORLD of the page (CDP ``Page.createIsolatedWorld``),
so a page cannot tamper with what it reports and a field's value is never read.

THE THREAD. Every Playwright call runs on this browser's own thread
(:class:`~iron_jarvis.browser.edge_host.Host`); the daemon's loop only awaits a
future from it. A command that lost its answer (a time limit, Edge gone
mid-action) raises ``ACTION_TIMEOUT``, which the acting tools report as an
unknown outcome, never a retry (``docs/rules/browser.md``).

LOCAL ONLY (next leaps 07-c). Local only work opens only this PC and the user's
own network in the Jarvis browser: an address outside them is refused in words
BEFORE Edge starts (:data:`LOCAL_ONLY`, judged by name, ``egress.private_host``),
and Edge itself runs behind the refusing proxy that already holds the agent
browser (``harness/page_browser.refusing_proxy``): everything outside this PC
and the network goes to a port that refuses it, below anything a page can do
(a link, a redirect, a script). Edge is restarted when the work's kind changes
(Local only, then not, then Local only), and a page left open by work that was
not Local only is never read or acted on from Local only work
(:data:`LOCAL_ONLY_OPEN_FIRST`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import threading
import time
from pathlib import Path
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Iterator

from ..core.logging import get_logger
from . import edge_host as EH
from . import protocol as P
from .errors import BrowserError, BrowserErrorCode

logger = get_logger(__name__)

#: The folder under the state home that holds the Jarvis browser (a protected
#: root: no file tool reads it, no backup holds it).
FOLDER = "jarvis-browser"
#: Its one kept profile, inside :data:`FOLDER`.
PROFILE = "profile"

#: Closed after this many seconds with no command ("a few idle minutes").
IDLE_CLOSE_S = 300.0
#: The idle watcher looks at most this often, and only while Edge runs.
IDLE_CHECK_S = 30.0
#: Starting Edge (and its driver).
START_TIMEOUT_S = 45.0
#: Opening a page.
OPEN_TIMEOUT_S = 30.0
#: One page method (read, click, type, key, scroll) or a picture.
ACTION_TIMEOUT_S = 15.0
#: The daemon waits this much longer than an action's own limit before it
#: gives up on the browser thread (the answer is then unknown).
HARD_EXTRA_S = 10.0
#: Waiting for the action lock (one action at a time).
LOCK_WAIT_S = 30.0
#: A polite close of the sign-in window, before it is ended as a tree.
WINDOW_CLOSE_WAIT_S = 10.0

VIEWPORT = {"width": 1280, "height": 800}
#: The isolated world's name, and the one global the page reader installs.
WORLD_NAME = "ironjarvis-jarvis-browser"
READER_ENTRY = "__ironJarvisManaged"
#: The built page reader, inside the add-on folder (``dist/**`` ships).
READER_FILE = "dist/managed-content.js"

#: Edge's switches for the automated browser, beside Playwright's own.
EDGE_ARGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-sync",
    "--mute-audio",
)
#: The sign-in window: a normal Edge on the same profile, nothing attached.
WINDOW_ARGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-sync",
    "--disable-background-mode",
)

WINDOW_OPEN = (
    "You have the Jarvis browser open. Nothing was done in it. When you have "
    "finished signing in, close its window and ask again."
)
#: 07-c: a task is being recorded in the Jarvis browser itself (the person
#: is using its window): nothing else is done in it until they stop.
RECORDING_OPEN = (
    "You are recording a task in the Jarvis browser. Nothing else was done in it. "
    "Stop the recording on the Jarvis browser card first."
)
#: 07-c: the binding the page reader sends each recorded step through
#: (``content/managed.ts``'s ``RECORD_BINDING``).
RECORD_BINDING = "__ironJarvisRecordStep"
#: 07-c: how often the recording window's pages are looked at (a new page
#: gets the recorder; steps with no binding are taken).
RECORD_POLL_S = 0.5
LOCAL_ONLY = (
    "This is Local only work, so the Jarvis browser opens only pages on this PC and "
    "your own network. It opened nothing, and no page was read or sent anywhere."
)
#: 07-c: Local only work, and the Jarvis browser is not open on pages from
#: this PC and the network only (or not open at all).
LOCAL_ONLY_OPEN_FIRST = (
    "This is Local only work, and the Jarvis browser has no page from this PC or your "
    "own network open, so nothing was read or done in it. Open such a page first."
)
#: The wire methods that open a page (judged by their address under Local only).
OPEN_METHODS = frozenset({P.METHOD_NAVIGATE, P.METHOD_CREATE_TAB})

#: 07-c: an open is in flight in this context (``browser/tools`` sets it
#: around a navigate or a new tab whose address was judged): the commands it
#: makes first (finding its tab) may start Edge of the kind the work needs.
_OPENING: "ContextVar[bool]" = ContextVar("ironjarvis_jarvis_opening", default=False)


@contextlib.contextmanager
def opening() -> "Iterator[None]":
    """Mark an open in flight in this context (see :data:`_OPENING`)."""
    token = _OPENING.set(True)
    try:
        yield
    finally:
        _OPENING.reset(token)
NO_EDGE = (
    "The Jarvis browser needs Microsoft Edge on this PC, and Edge was not found. "
    "Install Microsoft Edge to use it."
)
NO_PLAYWRIGHT = (
    "The Jarvis browser is missing part of itself in this install of Iron Jarvis (its "
    "browser driver). Reinstall Iron Jarvis to bring it back."
)
NO_DRIVER_NODE = (
    "The Jarvis browser starts only inside the Iron Jarvis app, and this copy of Iron "
    "Jarvis was started without it. Open the Iron Jarvis app and try again."
)
NO_READER = (
    "The Jarvis browser cannot read pages in this install of Iron Jarvis (its page "
    "reader is missing). Reinstall Iron Jarvis to bring it back."
)
NO_JOB = (
    "The Jarvis browser was not started: Windows would not let Iron Jarvis hold its "
    "processes so that they end when Iron Jarvis does. Restart Iron Jarvis and try again."
)
BUSY = "The Jarvis browser is still busy with another action. Try again in a moment."
#: 07-a review (round 4): the look at its tabs before a page action got no
#: answer in time (:meth:`ManagedBackend.peek_tab`), so nothing was sent.
NO_ANSWER = "The Jarvis browser did not answer, so nothing was done. Try again in a moment."
#: Typing into a password or payment field is refused in these words, by the
#: tools (``browser/tools._jarvis_site_gate``) and by the page reader itself
#: (``content/managed.ts``, mapped in :meth:`ManagedBackend._dispatch`).
NO_PASSWORDS = (
    "This is a password or payment field. Jarvis never types into one in the Jarvis "
    "browser. Nothing was typed. If the site wants you to sign in, open the Jarvis "
    "browser from its card on the Browser page and sign in yourself, then ask again."
)
#: The page reader's mark on that refusal (``content/managed.ts``).
SENSITIVE_FIELD_MARK = "sensitive_field"


def downloads_folder() -> Path:
    """07-b: where the Jarvis browser saves a download: a folder of its own
    in the user's Downloads folder (never inside the profile, a protected
    folder the file tools cannot read)."""
    return Path.home() / "Downloads" / "Jarvis browser"


#: Windows reserved DOS device stems (case-insensitive) that cannot be used
#: as file basenames even with extensions (C15-C14).
_WINDOWS_RESERVED_STEMS: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_ILLEGAL_DOWNLOAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_MAX_DOWNLOAD_NAME_LEN = 180


def _sanitize_download_name(raw: str) -> str:
    """Return a Windows- and POSIX-safe leaf filename (C15-C14).

    Strips path separators, NTFS Alternate Data Stream suffixes (``:ads``),
    control/NUL and Windows-illegal characters, and leading/trailing dots or
    spaces; prefixes reserved DOS device stems (``CON``, ``NUL``, ``COM1``..
    ``LPT9``) so downloads never target a device or silently discard data.
    """
    text = str(raw or "").strip()
    parts = [p for p in re.split(r"[\\/]+", text) if p]
    leaf = parts[-1] if parts else ""
    # Drop NTFS Alternate Data Stream suffix before general char filtering.
    if ":" in leaf:
        leaf = leaf.split(":", 1)[0]
    leaf = _ILLEGAL_DOWNLOAD_CHARS.sub("", leaf)
    leaf = leaf.strip(". ")
    if not leaf or leaf in (".", ".."):
        return "download"
    # Windows matches reserved device names against the stem before the FIRST dot.
    first_stem = leaf.split(".", 1)[0].rstrip(". ").lower()
    if first_stem in _WINDOWS_RESERVED_STEMS:
        leaf = f"_{leaf}"
    if len(leaf) > _MAX_DOWNLOAD_NAME_LEN:
        p = Path(leaf)
        ext = p.suffix.rstrip(". ")
        if ext and len(ext) <= 24:
            keep = max(1, _MAX_DOWNLOAD_NAME_LEN - len(ext))
            stem = p.stem[:keep].rstrip(". ") or "download"
            leaf = f"{stem}{ext}"
        else:
            leaf = leaf[:_MAX_DOWNLOAD_NAME_LEN].rstrip(". ") or "download"
    return leaf


def _is_link_or_junction(path: Path) -> bool:
    """True when *path* is a symlink or Windows NTFS junction/reparse point (C18-C10)."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(str(path)):
                return True
        except OSError:
            return True
    if os.name == "nt":
        try:
            st = os.lstat(path)
            if getattr(st, "st_file_attributes", 0) & 0x400:
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return False


def _ensure_safe_download_folder(folder: Path, *, root: "Path | None" = None) -> Path:
    """Verify *folder* (and every component inside *root*, plus any Windows
    NTFS junction ancestor) is not a symlink or junction, create *folder*, and
    return its resolved path. Raises ``ValueError`` on link/escape (C18-C10)."""
    if _is_link_or_junction(folder):
        raise ValueError("download folder cannot be a symbolic link or junction")
    # Walk from folder up toward root (if provided and lexically enclosing) or
    # check parent junctions so `<tmp>/junc/nested` is also caught.
    if root is not None:
        try:
            rel = folder.relative_to(root)
        except ValueError:
            rel = None
        if rel is not None:
            cur = root
            if _is_link_or_junction(cur):
                raise ValueError("download root cannot be a symbolic link or junction")
            for part in rel.parts:
                cur = cur / part
                if _is_link_or_junction(cur):
                    raise ValueError("download folder traverses a symbolic link or junction")
    else:
        cur = folder
        for _ in range(64):
            if _is_link_or_junction(cur):
                # On POSIX ignore OS-level root symlinks (e.g. macOS /var -> /private/var)
                # above the immediate folder and its parent; on Windows junctions are never OS roots.
                if os.name == "nt" or cur == folder or cur == folder.parent:
                    raise ValueError("download folder traverses a symbolic link or junction")
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    folder.mkdir(parents=True, exist_ok=True)
    if _is_link_or_junction(folder):
        raise ValueError("download folder cannot be a symbolic link or junction")
    resolved = folder.resolve(strict=True)
    if root is not None:
        try:
            root_res = root.resolve(strict=False)
            if not resolved.is_relative_to(root_res):
                raise ValueError("download folder escaped root")
        except OSError as exc:
            raise ValueError("download folder could not be resolved") from exc
    return resolved


def free_name(folder: Path, name: str) -> Path:
    """``folder/name``, or ``folder/name (2)`` and so on when taken. BLOCKING."""
    folder = Path(folder)
    if _is_link_or_junction(folder):
        raise ValueError("download folder cannot be a symbolic link or junction")
    safe = _sanitize_download_name(name)
    p = Path(safe)
    base = p.stem.strip(". ") or "download"
    ext = p.suffix.rstrip(". ")
    if base.split(".", 1)[0].rstrip(". ").lower() in _WINDOWS_RESERVED_STEMS:
        base = f"_{base}"
    target = folder / f"{base}{ext}"
    n = 2
    while os.path.lexists(target) and n <= 1000:
        target = folder / f"{base} ({n}){ext}"
        n += 1
    while os.path.lexists(target):
        target = folder / f"{base} ({secrets.token_hex(4)}){ext}"
    return target


async def _maybe_await(value: Any) -> Any:
    if asyncio.iscoroutine(value) or isinstance(value, asyncio.Future):
        return await value
    return value


def folder_of(home: "str | Path") -> Path:
    """``<home>/jarvis-browser``: the protected root."""
    return Path(home) / FOLDER


def profile_of(home: "str | Path") -> Path:
    """``<home>/jarvis-browser/profile``: the kept profile."""
    return folder_of(home) / PROFILE


def reader_path() -> "Path | None":
    """The built page reader (``dist/managed-content.js`` in the add-on
    folder the doctor finds: the repository in a source run, the installed
    app's ``browser-addon`` folder in the packaged one), or None. BLOCKING."""
    try:
        from ..onboarding.doctor import browser_addon_dir

        folder = browser_addon_dir()
    except Exception:  # noqa: BLE001
        folder = None
    if folder is None:
        return None
    path = Path(folder) / READER_FILE
    return path if path.is_file() else None


#: Common second-level registry labels under 2-letter ccTLDs (e.g. ``co.uk``,
#: ``com.au``, ``gov.uk``, ``or.jp``) plus well-known multi-label platform
#: suffixes so ``site_domains`` never widens Forget/clear_site to a public
#: suffix shared by unrelated sites (C10-C6).
_CC_SECOND_LEVEL_PUBLIC_LABELS: frozenset[str] = frozenset({
    "ac", "ad", "biz", "co", "com", "ed", "edu", "ernet", "firm", "gen",
    "go", "gob", "gouv", "gov", "gr", "gv", "id", "ind", "info", "int",
    "lg", "ltd", "me", "mil", "mod", "ne", "net", "nhs", "nic", "nom",
    "or", "org", "parliament", "plc", "police", "priv", "pro", "rec",
    "res", "sch", "store", "web",
})
_MULTI_LABEL_PUBLIC_SUFFIXES: frozenset[str] = frozenset({
    "amazonaws.com", "appspot.com", "azurewebsites.net", "blogspot.com",
    "cloudfront.net", "eu.com", "eu.org", "firebaseapp.com", "fly.dev",
    "github.io", "gitlab.io", "herokuapp.com", "netlify.app", "onrender.com",
    "pages.dev", "r2.dev", "railway.app", "s3.amazonaws.com", "tumblr.com",
    "uk.com", "us.com", "vercel.app", "web.app", "wordpress.com", "workers.dev",
})


def _strip_host_brackets(host: str) -> str:
    name = str(host or "").strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    return name.strip(".")


def _is_public_suffix(domain: str) -> bool:
    if domain in _MULTI_LABEL_PUBLIC_SUFFIXES:
        return True
    labels = domain.split(".")
    if len(labels) == 2 and len(labels[1]) == 2 and labels[1].isalpha():
        return labels[0] in _CC_SECOND_LEVEL_PUBLIC_LABELS
    return False


def site_domains(host: str) -> list[str]:
    """``host`` and its parent registrable domains of two labels or more, most
    specific first (``www.example.com`` -> ``www.example.com``, ``example.com``),
    never widening to a multi-label public suffix (``co.uk``, ``com.au``). An
    address (``127.0.0.1``, ``::1``) or a one-label name is only itself."""
    name = _strip_host_brackets(host)
    if not name:
        return []
    if re.fullmatch(r"[0-9.]+", name) or ":" in name:
        return [name]
    labels = name.split(".")
    if len(labels) < 2:
        return [name]
    out = [name]
    for i in range(1, len(labels) - 1):
        parent = ".".join(labels[i:])
        if _is_public_suffix(parent):
            break
        out.append(parent)
    return out


def cookie_domain_pattern(host: str) -> "re.Pattern[str]":
    """The cookie domains Forget clears for ``host``: the host and its
    sub-domains, and its parent domains (with or without the leading dot)."""
    domains = site_domains(host)
    first = re.escape(domains[0]) if domains else "$^"
    parents = "".join("|" + re.escape(d) for d in domains[1:])
    return re.compile(r"^\.?(?:(?:[a-z0-9_-]+\.)*" + first + parents + r")$")


def site_origins(host: str) -> list[str]:
    """The http and https addresses of ``host`` and of its parent domains
    (bracketing IPv6 literals as ``https://[::1]``)."""
    out: list[str] = []
    for d in site_domains(host):
        authority = f"[{d}]" if ":" in d else d
        for scheme in ("https", "http"):
            out.append(f"{scheme}://{authority}")
    return out


def host_of_origin(origin: str) -> str:
    """The host of an origin (``https://a.example:8443`` -> ``a.example``,
    ``http://[::1]:8080`` -> ``::1``)."""
    from urllib.parse import urlsplit

    raw = str(origin or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
        if parsed.hostname:
            return parsed.hostname.lower().rstrip(".")
    except ValueError:
        pass
    rest = raw.split("://", 1)[-1]
    if rest.startswith("["):
        end = rest.find("]")
        return rest[1:end].lower() if end > 0 else rest[1:].lower()
    return rest.rsplit(":", 1)[0].lower() if rest.count(":") == 1 else rest.lower()


def _host_in(name: str, host: str) -> bool:
    """Whether ``name`` is ``host``, one of its sub-domains or one of its
    parent domains."""
    norm_name = _strip_host_brackets(name)
    norm_host = _strip_host_brackets(host)
    if not norm_name or not norm_host:
        return False
    if ":" in norm_host or re.fullmatch(r"[0-9.]+", norm_host):
        return norm_name == norm_host
    return norm_name in site_domains(norm_host) or norm_name.endswith("." + norm_host)


def _refuse(words: str) -> BrowserError:
    """A refusal in plain words that is never read as a lost answer."""
    return BrowserError(BrowserErrorCode.PERMISSION_DENIED, message=words)


def _local_only_now() -> bool:
    """Whether the work in flight in THIS context is Local only. Unknown
    reads as Local only (the stricter)."""
    try:
        from ..providers.egress import current_scope

        return bool(current_scope().on)
    except Exception:  # noqa: BLE001
        return True


def seed_profile(profile: Path) -> None:
    """BLOCKING: make the profile folder, and on its first use tell Edge not
    to keep running in the background after its window closes (so the
    sign-in window's close ends it, and the lock with it)."""
    profile.mkdir(parents=True, exist_ok=True)
    state = profile / "Local State"
    if not state.exists():
        with contextlib.suppress(OSError):
            state.write_text(json.dumps({"background_mode": {"enabled": False}}), encoding="utf-8")


# --------------------------------------------------------------------------- #
# the real browser: Edge through Playwright, on the browser thread
# --------------------------------------------------------------------------- #


class EdgePageHost:
    """The Jarvis browser's Edge, driven by Playwright's async API on the
    browser thread. :meth:`kill` is the one method another thread may call."""

    def __init__(
        self, *, edge: str, profile: Path, reader: str, node: str = "",
        downloads: "Path | None" = None, on_download: "Callable[[dict[str, Any]], Any] | None" = None,
        local_only: bool = False, visible: bool = False,
    ) -> None:
        self._edge = edge
        #: 07-c: a window the person sees (recording a task); headless otherwise.
        self.visible = bool(visible)
        #: 07-c: the CDP sessions the record binding was added on.
        self._armed: set[int] = set()
        #: 07-c: Edge behind the refusing proxy (Local only work).
        self.local_only = bool(local_only)
        self._refuser: Any = None
        self._profile = profile
        self._reader = reader
        self._node = node
        #: 07-b: where a download is saved (the folder the card names), and
        #: who is told of it (``ManagedBackend.note_download``).
        self._downloads = downloads
        self._on_download = on_download
        self._px = EH.EdgeProcesses(background=False)
        self._ctx: Any = None
        self._closed = False
        #: id(page) -> (the page itself, cdp session, frame id, loader id,
        #: execution context id). The entry holds the page, so its id is not
        #: handed to another page while the entry stands, and an entry whose
        #: page is no longer open is dropped (see :meth:`_forget_closed_worlds`).
        self._worlds: dict[int, tuple[Any, Any, str, str, int]] = {}

    async def start(self) -> None:
        work = self._profile.parent
        temp = work / "tmp"
        await asyncio.to_thread(temp.mkdir, parents=True, exist_ok=True)
        try:
            pw = await self._px.start_driver(temp=str(temp), node=self._node)
        except EH.NoJob:
            raise _refuse(NO_JOB) from None
        self._px.after_kill = self._drop_refuser
        launch_env = EH.browser_child_env()
        launch_env["TEMP"] = launch_env["TMP"] = str(temp)
        self._ctx = await pw.chromium.launch_persistent_context(
            str(self._profile),
            executable_path=self._edge,
            headless=not self.visible,
            viewport=dict(VIEWPORT),
            # 07-b: a download is accepted and saved into the folder the card
            # names, then goes through the same verified list as Your
            # browser's (``ManagedBackend.note_download``).
            accept_downloads=self._downloads is not None,
            handle_sigint=False,
            handle_sigterm=False,
            handle_sighup=False,
            args=self.launch_args(),
            env=launch_env,
            timeout=START_TIMEOUT_S * 1000,
        )
        self._ctx.on("close", lambda *_a: setattr(self, "_closed", True))
        if self._downloads is not None:
            for page in list(self._ctx.pages):
                page.on("download", self._saved_download)
            self._ctx.on("page", lambda page: page.on("download", self._saved_download))
        self._px.remember(self._px.members())

    def launch_args(self) -> list[str]:
        """Edge's switches: :data:`EDGE_ARGS`, and for Local only work the
        refusing proxy (``harness/page_browser.refusing_proxy``, ONE
        definition of "this PC and your own network"), whose socket is kept
        until Edge is gone."""
        args = list(EDGE_ARGS)
        if self.local_only:
            from ..harness.page_browser import refusing_proxy

            self._drop_refuser()
            self._refuser, proxy = refusing_proxy()
            args += proxy
        return args

    def _drop_refuser(self) -> None:
        refuser, self._refuser = self._refuser, None
        if refuser is not None:
            with contextlib.suppress(Exception):
                refuser.close()

    async def _saved_download(self, download: Any) -> None:
        """07-b: save one download into the card's folder under a name not
        taken yet, and report it. Never raises (a failed save is logged)."""
        try:
            folder = Path(self._downloads or ".")
            folder_resolved = await asyncio.to_thread(_ensure_safe_download_folder, folder)
            name = _sanitize_download_name(str(download.suggested_filename or "download"))
            target = await asyncio.to_thread(free_name, folder, name)

            def _verify_target() -> None:
                if _is_link_or_junction(folder):
                    raise ValueError("download folder is a symbolic link or junction")
                if os.path.lexists(target) or _is_link_or_junction(target):
                    raise ValueError("download target already exists or is a link")
                if not target.resolve(strict=False).is_relative_to(folder_resolved):
                    raise ValueError("download target escaped downloads folder")

            await asyncio.to_thread(_verify_target)
            await download.save_as(str(target))
            size = await asyncio.to_thread(lambda: target.stat().st_size)
            if self._on_download is not None:
                await _maybe_await(self._on_download({
                    "filename": str(target.resolve()),
                    "source_url": str(getattr(download, "url", "") or ""),
                    "final_url": str(getattr(download, "url", "") or ""),
                    "bytes": int(size),
                }))
        except Exception:  # noqa: BLE001
            logger.warning("a download in the Jarvis browser could not be saved", exc_info=True)

    async def clear_site(self, host: str) -> None:
        """Forget what the kept profile holds for ``host``: the cookies set on
        it, on its sub-domains and on its parent domains (a sign-in cookie is
        often set on ``.example.com`` for ``www.example.com``), and the saved
        site data (local storage, IndexedDB, caches, service workers) of its
        addresses and of any open tab on it."""
        await self._ctx.clear_cookies(domain=cookie_domain_pattern(host))
        pages = list(self._ctx.pages)
        page = pages[0] if pages else await self._ctx.new_page()
        origins = set(site_origins(host))
        for open_page in pages:
            here = P.page_origin(self.page_url(open_page))
            if here and _host_in(host_of_origin(here), host):
                origins.add(here)
        session = await self._ctx.new_cdp_session(page)
        try:
            for origin in sorted(origins):
                await session.send(
                    "Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"}
                )
        finally:
            with contextlib.suppress(Exception):
                await session.detach()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self._px.note_tree)
        try:
            if self._ctx is not None:
                await self._ctx.close()
        finally:
            self._ctx = None
            await self._px.stop_playwright()
            self._drop_refuser()

    def kill(self) -> list[int]:
        try:
            return self._px.kill()
        finally:
            self._drop_refuser()

    def pids(self) -> list[int]:
        return self._px.pids()

    def alive(self) -> bool:
        if self._px.killed or self._ctx is None or self._closed:
            return False
        return self._px.driver_running()

    def pages(self) -> list[Any]:
        return list(self._ctx.pages) if self._ctx is not None else []

    async def new_page(self) -> Any:
        return await self._ctx.new_page()

    async def close_page(self, page: Any) -> None:
        self._worlds.pop(id(page), None)
        await page.close()

    async def bring_to_front(self, page: Any) -> None:
        await page.bring_to_front()

    def page_url(self, page: Any) -> str:
        try:
            return str(page.url or "")
        except Exception:  # noqa: BLE001
            return ""

    async def page_title(self, page: Any) -> str:
        try:
            return str(await page.title())
        except Exception:  # noqa: BLE001
            return ""

    async def goto(self, page: Any, url: str, timeout_s: float) -> None:
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)

    async def screenshot(self, page: Any, *, jpeg: bool = False) -> bytes:
        if jpeg:
            return await page.screenshot(type="jpeg", quality=70, timeout=10_000)
        return await page.screenshot(type="png", timeout=10_000)

    def _forget_closed_worlds(self) -> None:
        """Drop the kept world of every page that is no longer open (a pop-up
        or a page that closed itself never passes through :meth:`close_page`),
        matched by the page object itself, never by its id alone."""
        open_pages = {id(p): p for p in self.pages()}
        for key, entry in list(self._worlds.items()):
            if open_pages.get(key) is not entry[0]:
                self._worlds.pop(key, None)

    async def _world(self, page: Any, *, fresh: bool = False) -> tuple[Any, int]:
        """The page's isolated world with the reader installed: one per
        document (a new document, a new world; the reader's element ids live
        as long as the document)."""
        self._forget_closed_worlds()
        known = self._worlds.get(id(page))
        session = known[1] if known else await self._ctx.new_cdp_session(page)
        tree = await session.send("Page.getFrameTree")
        frame = dict(tree.get("frameTree", {}).get("frame", {}))
        frame_id, loader = str(frame.get("id") or ""), str(frame.get("loaderId") or "")
        if known and not fresh and known[2] == frame_id and known[3] == loader:
            return session, known[4]
        made = await session.send(
            "Page.createIsolatedWorld",
            {"frameId": frame_id, "worldName": WORLD_NAME, "grantUniveralAccess": False},
        )
        context_id = int(made["executionContextId"])
        installed = await session.send(
            "Runtime.evaluate", {"expression": self._reader, "contextId": context_id}
        )
        if installed.get("exceptionDetails"):
            raise BrowserError(BrowserErrorCode.EXTENSION_ERROR, detail="the page reader did not start")
        self._worlds[id(page)] = (page, session, frame_id, loader, context_id)
        return session, context_id

    async def record_pump(self, page: Any, on_step: "Callable[[str], None]") -> dict[str, Any]:
        """07-c: the recorder in ``page``'s document: the binding the page
        reader sends each step through (added once per CDP session; the world
        is made afresh after it so the binding is in it), then
        ``record_start`` (idempotent per document) and ``record_take`` (steps
        that had no binding to go to). ``on_step`` gets each binding call's
        payload. ``{"steps": [...], "url": str, "idle": bool}``."""
        session, _ctx = await self._world(page)
        if id(session) not in self._armed:
            self._armed.add(id(session))

            def _called(event: Any) -> None:
                if isinstance(event, dict) and event.get("name") == RECORD_BINDING:
                    on_step(str(event.get("payload") or ""))

            session.on("Runtime.bindingCalled", _called)
            await session.send("Runtime.enable")
            await session.send(
                "Runtime.addBinding", {"name": RECORD_BINDING, "executionContextName": WORLD_NAME}
            )
            await self._world(page, fresh=True)
        await self.page_call(page, "record_start", {})
        taken = await self.page_call(page, "record_take", {})
        result = dict(taken.get("result") or {}) if taken.get("ok") else {}
        return {
            "steps": list(result.get("steps") or []),
            "url": self.page_url(page),
            "idle": result.get("idle") is True,
        }

    async def record_stop(self, page: Any) -> list[Any]:
        """07-c: stop the recorder in ``page``'s document; the steps it still
        held."""
        reply = await self.page_call(page, "record_stop", {})
        result = dict(reply.get("result") or {}) if reply.get("ok") else {}
        return list(result.get("steps") or [])

    async def page_call(self, page: Any, op: str, params: dict[str, Any]) -> dict[str, Any]:
        """Run one of the six page operations in the page's isolated world."""
        expression = f"globalThis.{READER_ENTRY}({json.dumps(op)}, {json.dumps(params)})"
        for attempt in (0, 1):
            session, context_id = await self._world(page, fresh=bool(attempt))
            reply = await session.send(
                "Runtime.evaluate",
                {"expression": expression, "contextId": context_id, "returnByValue": True},
            )
            if reply.get("exceptionDetails") and attempt == 0:
                continue  # the document changed under the cached world: once more, fresh
            value = dict(reply.get("result", {})).get("value")
            if isinstance(value, dict):
                return value
            break
        raise BrowserError(BrowserErrorCode.EXTENSION_ERROR, detail="the page reader gave no answer")


# --------------------------------------------------------------------------- #
# the sign-in window: a normal Edge on the same profile, nothing attached
# --------------------------------------------------------------------------- #


def _start_window(edge: str, profile: Path) -> Any:
    """BLOCKING: the visible Edge window, through ``core/procs`` (its own
    kill-on-close job: it ends with Iron Jarvis)."""
    from ..core import procs

    argv = [edge, f"--user-data-dir={profile}", *WINDOW_ARGS, "about:blank"]
    return procs.spawn(argv, no_window=False, env=EH.browser_child_env())


def _end_window(proc: Any) -> None:
    """BLOCKING: ask the window to close (Edge saves its sign-ins), then end
    it as a tree if it is still there. Never raises."""
    from ..core import procs

    try:
        if proc.poll() is None and os.name == "nt":
            windir = os.environ.get("SystemRoot", r"C:\Windows")
            taskkill = os.path.join(windir, "System32", "taskkill.exe")
            if not os.path.exists(taskkill):
                taskkill = "taskkill"
            procs.run([taskkill, "/PID", str(proc.pid)], timeout=WINDOW_CLOSE_WAIT_S)
            with contextlib.suppress(Exception):
                proc.wait(timeout=WINDOW_CLOSE_WAIT_S)
        elif proc.poll() is None:
            sigterm = getattr(signal, "SIGTERM", None)
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            getpgrp = getattr(os, "getpgrp", None)
            sent = False
            if sigterm is not None and callable(killpg):
                try:
                    stamped = getattr(proc, "_ij_pgid", 0)
                    valid_stamped = isinstance(stamped, int) and not isinstance(stamped, bool) and stamped > 0
                    pgid = (
                        stamped
                        if valid_stamped
                        else (getpgid(proc.pid) if callable(getpgid) else 0)
                    )
                    own_pgid = getpgrp() if callable(getpgrp) else (getpgid(0) if callable(getpgid) else None)
                    proc_pid = getattr(proc, "pid", None)
                    if (
                        isinstance(pgid, int)
                        and not isinstance(pgid, bool)
                        and pgid > 0
                        and pgid != os.getpid()
                        and (own_pgid is None or pgid != own_pgid)
                        and (valid_stamped or pgid == proc_pid)
                    ):
                        killpg(pgid, sigterm)
                        sent = True
                except OSError:
                    pass
            if not sent and hasattr(proc, "terminate"):
                proc.terminate()
            with contextlib.suppress(Exception):
                proc.wait(timeout=WINDOW_CLOSE_WAIT_S)
    except Exception:  # noqa: BLE001
        pass
    with contextlib.suppress(Exception):
        procs.kill_tree(proc)
    with contextlib.suppress(Exception):
        procs.release(proc)


# --------------------------------------------------------------------------- #
# the backend
# --------------------------------------------------------------------------- #


class ManagedBackend:
    """The transport a :class:`~iron_jarvis.browser.service.BrowserRuntime`
    holds for the Jarvis browser: ``command``, ``status``, ``connected`` and
    the runtime's hooks, like ``ExtensionBackend``. Holds no policy: access,
    the risk door and site consent are decided before a command reaches it.

    ``host_factory`` builds the page host (tests pass a fake); ``clock`` is
    read for the idle close; ``idle_wait`` is what the idle watcher awaits
    between two looks (``asyncio.sleep``; a test passes a waiter it releases,
    so the watcher itself is proved with no real time passing);
    ``window_starter`` / ``window_ender`` start and end the sign-in window
    (tests pass fakes)."""

    #: Not a socket: there is never a pairing connection to release.
    connection = None

    def __init__(
        self,
        *,
        home: "str | Path",
        host_factory: "Callable[..., Any] | None" = None,
        clock: Callable[[], float] = time.monotonic,
        idle_s: float = IDLE_CLOSE_S,
        idle_wait: "Callable[[float], Awaitable[Any]] | None" = None,
        window_starter: "Callable[[str, Path], Any] | None" = None,
        window_ender: "Callable[[Any], None] | None" = None,
        edge_finder: "Callable[[], str] | None" = None,
    ) -> None:
        self.home = Path(home)
        self.root = folder_of(home)
        self.profile = profile_of(home)
        self._factory = host_factory
        self._clock = clock
        self.idle_s = float(idle_s)
        self._idle_wait: "Callable[[float], Awaitable[Any]]" = idle_wait or asyncio.sleep
        self._window_starter = window_starter or _start_window
        self._window_ender = window_ender or _end_window
        self._edge_finder = edge_finder or EH.edge_executable
        self._thread = EH.Host("ij-jarvis-browser")
        #: 07-b: the folder the Jarvis browser saves downloads into (the card
        #: names it), and the bus its verified downloads are published on
        #: (the platform sets it), so ``download_manage`` sees them.
        self.downloads_dir: Path = downloads_folder()
        self.event_bus: Any = None
        # The runtime's hooks (``BrowserRuntime.__init__`` installs them).
        self.access_reader: "Callable[[], str] | None" = None
        self.on_tab_removed: "Callable[[Any], None] | None" = None
        self.on_browser_session: "Callable[[Any], None] | None" = None
        self.snapshot_invalidator: "Callable[[Any], None] | None" = None
        #: The tab in front (``BrowserRuntime.effective_tab`` reads it).
        self.active_tab: dict[str, Any] = {}
        # Browser-thread state.
        self._host: Any = None
        self._lock: "asyncio.Lock | None" = None
        self._ids: dict[int, Any] = {}
        self._page_ids: dict[int, int] = {}
        self._next_id = 1
        self._front: "int | None" = None
        self._watcher: "asyncio.Task[None] | None" = None
        # Any-thread state.
        self._state = threading.Lock()
        self._running = False
        #: 07-c: the running Edge sits behind the refusing proxy (Local only).
        self._local_mode = False
        self._last_used = 0.0
        self._window: Any = None
        self._view: dict[str, Any] = {}
        #: 07-c: a task being recorded in the Jarvis browser itself, until
        #: Stop takes it (``recording()`` is False once it ended by itself).
        self._recording: Any = None
        self._record_task: "asyncio.Task[None] | None" = None
        #: What the recording pump awaits between two looks (tests pass a
        #: waiter they release).
        self.record_wait: "Callable[[float], Awaitable[Any]]" = asyncio.sleep

    # -- what the card and the status read (never start anything) ------------

    @property
    def connected(self) -> bool:
        """Whether Edge is running for the Jarvis browser right now."""
        with self._state:
            return self._running

    def window_open(self) -> bool:
        """Whether the user's sign-in window is open (it holds the lock)."""
        with self._state:
            proc = self._window
        if proc is None:
            return False
        try:
            if proc.poll() is None:
                return True
        except Exception:  # noqa: BLE001
            return False
        self._window_gone(proc)
        return False

    def recording(self) -> bool:
        """07-c: whether a task is being recorded in the Jarvis browser now
        (its window is the person's until they stop)."""
        with self._state:
            rec = self._recording
        return rec is not None and not rec.ended

    def status(self) -> dict[str, Any]:
        with self._state:
            running, tabs = self._running, len(self._ids)
            rec = self._recording
        return {
            "connected": running,
            "browser_name": "Jarvis browser",
            "tab_count": tabs if running else 0,
            "window_open": self.window_open(),
            "host_permission": True,
            # 07-c: recording a task in it (how many steps so far), and
            # whether a recording that ended by itself waits to be taken.
            "recording": rec is not None and not rec.ended,
            "recorded_steps": rec.count() if rec is not None else 0,
            "recording_ended": str(rec.ended) if rec is not None else "",
        }

    def last_used(self) -> float:
        with self._state:
            return self._last_used

    async def note_download(self, report: dict[str, Any]) -> dict[str, Any] | None:
        """07-b: one finished download, checked as Your browser's are
        (``extension_backend.download_bus_payload``: an absolute path, or no
        path at all) and published as ``browser.download_completed`` with the
        same scrub, so the downloads list records it. Returns the payload, or
        None when nothing was published."""
        from .extension_backend import bus_payload, download_bus_payload

        payload, problem = download_bus_payload(dict(report or {}))
        if problem:
            logger.warning("a Jarvis browser download had no usable path: %s", problem)
            return None
        bus = self.event_bus
        if bus is None:
            return None
        published = bus_payload(P.EVENT_DOWNLOAD_COMPLETED, payload)
        await _maybe_await(bus.publish("browser.download_completed", published))
        return published

    def refusal_now(self, method: str = "", params: "dict[str, Any] | None" = None) -> str:
        """The words that refuse this command right now, or "": the sign-in
        window is open (:data:`WINDOW_OPEN`), or (07-c) the work in flight
        is Local only and the command would reach past this PC and the
        user's network (:meth:`local_refusal`). The tools read this BEFORE
        any card or site question (``browser/tools._bound_execute``, with the
        tool's method and arguments); :meth:`command` reads it again. A
        caller that names no method is told only of the window."""
        if self.window_open():
            return WINDOW_OPEN
        if self.recording():
            return RECORDING_OPEN
        if method and _local_only_now():
            return self.local_refusal(method, params)
        return ""

    def local_refusal(self, method: str, params: "dict[str, Any] | None" = None) -> str:
        """07-c, for Local only work: an open of an address outside this PC
        and the user's network (judged by NAME, never a DNS answer) is
        :data:`LOCAL_ONLY`; any other command needs Edge running in Local
        only mode, behind the refusing proxy (:data:`LOCAL_ONLY_OPEN_FIRST`
        otherwise, so a page another kind of work left open is never read
        from here). The status answers always. Never raises."""
        if method == P.METHOD_STATUS:
            return ""
        if method in OPEN_METHODS:
            url = str((params or {}).get("url") or "").strip()
            if not url or url == "about:blank":
                return ""
            try:
                from ..providers.egress import private_host

                return "" if private_host(url) else LOCAL_ONLY
            except Exception:  # noqa: BLE001 — cannot tell: refuse
                return LOCAL_ONLY
        if _OPENING.get():
            # The open's own first steps (its address was judged above).
            return ""
        with self._state:
            running, local = self._running, self._local_mode
        return "" if running and local else LOCAL_ONLY_OPEN_FIRST

    # -- the transport ---------------------------------------------------------

    async def command(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Run one wire method in the Jarvis browser, starting it when a
        task needs it. Refused while the sign-in window is open, and in a
        Local only context."""
        if method == P.METHOD_STATUS:
            # What the card and browser_get_status read: never starts Edge,
            # and answers while the window is open or in a Local only chat.
            return self.status()
        words = self.refusal_now(method, params)
        if words:
            raise _refuse(words)
        # 07-c: the kind of Edge this command needs, read HERE (the work's
        # Local only scope lives in the caller's context, not on the browser
        # thread): Local only work, Edge behind the refusing proxy; an open
        # from other work, Edge without it; anything else, whichever runs.
        opening_now = method in OPEN_METHODS or _OPENING.get()
        want_local: "bool | None" = True if _local_only_now() else (False if opening_now else None)
        limit = float(timeout_s or (OPEN_TIMEOUT_S if method in (P.METHOD_NAVIGATE, P.METHOD_CREATE_TAB) else ACTION_TIMEOUT_S))
        try:
            return await asyncio.wait_for(
                self._thread.run(self._command(method, dict(params or {}), limit, want_local, opening_now)),
                START_TIMEOUT_S + limit + HARD_EXTRA_S,
            )
        except asyncio.TimeoutError:
            raise BrowserError(BrowserErrorCode.ACTION_TIMEOUT) from None

    async def _command(
        self, method: str, params: dict[str, Any], limit: float, want_local: "bool | None" = None,
        opening_now: bool = False,
    ) -> dict[str, Any]:
        if self._lock is None:
            self._lock = asyncio.Lock()
        try:
            await asyncio.wait_for(self._lock.acquire(), LOCK_WAIT_S)
        except asyncio.TimeoutError:
            raise _refuse(BUSY) from None
        try:
            if self.recording():
                # 07-c: read again under the lock a recording starts under.
                raise _refuse(RECORDING_OPEN)
            if want_local is True and not opening_now:
                # Read again under the lock: a command that is not an open
                # never starts (or restarts) Edge for Local only work.
                with self._state:
                    ready = self._running and self._local_mode
                if not ready:
                    raise _refuse(LOCAL_ONLY_OPEN_FIRST)
            await self._ensure_started(want_local)
            self._touch()
            try:
                return await asyncio.wait_for(self._dispatch(method, params, limit), limit + 1.0)
            except asyncio.TimeoutError:
                raise BrowserError(BrowserErrorCode.ACTION_TIMEOUT) from None
            except BrowserError:
                raise
            except Exception as exc:  # noqa: BLE001
                if self._host is not None and not self._host.alive():
                    # Edge went away mid-action: what it did is not known.
                    await self._drop_host()
                    raise BrowserError(BrowserErrorCode.ACTION_TIMEOUT) from None
                raise BrowserError(
                    BrowserErrorCode.EXTENSION_ERROR, detail=f"{type(exc).__name__}: {str(exc)[:200]}"
                ) from None
            finally:
                self._touch()
        finally:
            self._lock.release()

    def _touch(self) -> None:
        with self._state:
            self._last_used = self._clock()

    # -- life (browser thread) -------------------------------------------------

    async def _ensure_started(self, want_local: "bool | None" = None, visible: bool = False) -> None:
        """Edge running, of the kind asked for (07-c): ``True`` behind the
        refusing proxy, ``False`` without it, ``None`` whichever runs (a new
        one without it). A running Edge of the other kind is closed first
        (its tabs go with it)."""
        host = self._host
        if host is not None and host.alive():
            with self._state:
                local_now = self._local_mode
            if want_local is None or bool(want_local) == local_now:
                return
        if host is not None:
            await self._drop_host()
        local = bool(want_local)
        host = await self._make_host(local, visible)
        try:
            await asyncio.wait_for(host.start(), START_TIMEOUT_S)
        except BrowserError:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(host.kill)
            raise
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(host.kill)
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            raise BrowserError(
                BrowserErrorCode.EXTENSION_ERROR,
                detail=f"the Jarvis browser did not start ({type(exc).__name__})",
            ) from None
        self._host = host
        self._ids.clear()
        self._page_ids.clear()
        self._front = None
        with self._state:
            self._running = True
            self._local_mode = local
            self._last_used = self._clock()
        if not host.pages():
            await host.new_page()
        self._sync_pages()
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.get_running_loop().create_task(self._watch_idle())

    async def _make_host(self, local: bool = False, visible: bool = False) -> Any:
        if self._factory is not None:
            host = self._factory()
            with contextlib.suppress(Exception):
                host.local_only = bool(local)
            with contextlib.suppress(Exception):
                host.visible = bool(visible)
            return host
        edge = await asyncio.to_thread(self._edge_finder)
        if not edge:
            raise _refuse(NO_EDGE)
        node, kind = await asyncio.to_thread(EH.driver_status)
        if kind == EH.DRIVER_NO_PLAYWRIGHT:
            raise _refuse(NO_PLAYWRIGHT)
        if kind == EH.DRIVER_NO_NODE:
            raise _refuse(NO_DRIVER_NODE)
        found = await asyncio.to_thread(reader_path)
        if found is None:
            raise _refuse(NO_READER)
        reader = await asyncio.to_thread(found.read_text, encoding="utf-8")
        await asyncio.to_thread(seed_profile, self.profile)
        return EdgePageHost(
            edge=edge, profile=self.profile, reader=reader, node=node,
            downloads=self.downloads_dir, on_download=self.note_download,
            local_only=local, visible=visible,
        )

    async def _drop_host(self) -> None:
        host, self._host = self._host, None
        with self._state:
            self._running = False
            self._local_mode = False
        gone = list(self._ids)
        self._ids.clear()
        self._page_ids.clear()
        self._front = None
        self.active_tab = {}
        if host is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(host.close(), 8.0)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(host.kill)
        for tab_id in gone:
            self._tab_gone(tab_id)
        if self.snapshot_invalidator is not None:
            with contextlib.suppress(Exception):
                self.snapshot_invalidator(None)

    def close_if_idle(self, now: "float | None" = None) -> bool:
        """Whether the browser has been idle for :attr:`idle_s` (read through
        the injected clock). The watcher calls this and closes it when True;
        an action in progress is never idle."""
        with self._state:
            if not self._running:
                return False
            if self._recording is not None and not self._recording.ended:
                # 07-c: the person is recording in it: never closed under them.
                return False
            moment = self._clock() if now is None else float(now)
            return moment - self._last_used >= self.idle_s

    async def _watch_idle(self) -> None:
        """While Edge runs, and only then: close it after :attr:`idle_s`."""
        try:
            while self._host is not None:
                await self._idle_wait(min(IDLE_CHECK_S, max(1.0, self.idle_s / 4)))
                if self._lock is not None and self._lock.locked():
                    continue
                if self.close_if_idle():
                    await self.close_idle_now()
                    return
        except asyncio.CancelledError:
            return

    async def close_idle_now(self) -> bool:
        """BROWSER THREAD: close Edge when it is idle (the lock free and the
        clock past :attr:`idle_s`). Returns whether it was closed."""
        if self._lock is not None and self._lock.locked():
            return False
        if not self.close_if_idle():
            return False
        await self._drop_host()
        return True

    async def idle_check(self) -> bool:
        """From the daemon's loop: one idle check now (what the watcher does
        every :data:`IDLE_CHECK_S`)."""
        if not self.connected:
            return False
        return bool(await self._thread.run(self.close_idle_now()))

    async def close(self) -> None:
        """From the daemon's loop: close Edge now (nothing kept but the
        profile on disk)."""
        if self._thread.running():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._thread.run(self._drop_host()), 15.0)

    def shutdown(self) -> None:
        """Daemon shutdown, any thread: Edge, the sign-in window and the
        thread end."""
        host = self._host
        if host is not None:
            with contextlib.suppress(Exception):
                host.kill()
        with self._state:
            self._running = False
            proc, self._window = self._window, None
        if proc is not None:
            with contextlib.suppress(Exception):
                self._window_ender(proc)
        self._thread.stop()

    # -- the sign-in window ----------------------------------------------------

    async def open_window(self) -> dict[str, Any]:
        """Close the automated browser and open the profile in a normal,
        visible Edge window for the user. Returns ``{opened, already}``."""
        if self.window_open():
            return {"opened": True, "already": True}
        if self.recording():
            raise _refuse(RECORDING_OPEN)
        if self._thread.running():
            try:
                await asyncio.wait_for(self._thread.run(self._drop_for_window()), LOCK_WAIT_S + 15.0)
            except asyncio.TimeoutError:
                raise _refuse(BUSY) from None
        edge = await asyncio.to_thread(self._edge_finder)
        if not edge:
            raise _refuse(NO_EDGE)
        await asyncio.to_thread(seed_profile, self.profile)
        proc = await asyncio.to_thread(self._window_starter, edge, self.profile)
        with self._state:
            self._window = proc
        watcher = threading.Thread(
            target=self._wait_window, args=(proc,), name="ij-jarvis-browser-window", daemon=True
        )
        watcher.start()
        return {"opened": True, "already": False}

    async def _drop_for_window(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        await asyncio.wait_for(self._lock.acquire(), LOCK_WAIT_S)
        try:
            await self._drop_host()
        finally:
            self._lock.release()

    def _wait_window(self, proc: Any) -> None:
        with contextlib.suppress(Exception):
            proc.wait()
        self._window_gone(proc)

    def _window_gone(self, proc: Any) -> None:
        with self._state:
            if self._window is not proc:
                return
            self._window = None
        from ..core import procs

        with contextlib.suppress(Exception):
            procs.release(proc)

    async def close_window(self) -> bool:
        """End the sign-in window (asked to close first). Returns whether
        one was open."""
        with self._state:
            proc = self._window
        if proc is None:
            return False
        await asyncio.to_thread(self._window_ender, proc)
        self._window_gone(proc)
        return True

    # -- 07-c: recording a task in the Jarvis browser itself --------------------

    async def start_recording(self) -> dict[str, Any]:
        """Open the Jarvis browser in a window the person sees, with the
        recorder in every page (``content/recorder.ts`` in the page reader's
        isolated world). Nothing else is done in it until :meth:`stop_recording`
        (every command is refused with :data:`RECORDING_OPEN`). Refused while
        the sign-in window is open and in Local only work. Returns
        ``{recording, already}``."""
        if self.window_open():
            raise _refuse(WINDOW_OPEN)
        if _local_only_now():
            raise _refuse(LOCAL_ONLY)
        try:
            return await asyncio.wait_for(
                self._thread.run(self._start_recording()), START_TIMEOUT_S + LOCK_WAIT_S + HARD_EXTRA_S
            )
        except asyncio.TimeoutError:
            raise _refuse(BUSY) from None

    async def _start_recording(self) -> dict[str, Any]:
        from .jarvis_recorder import JarvisRecording

        if self._lock is None:
            self._lock = asyncio.Lock()
        try:
            await asyncio.wait_for(self._lock.acquire(), LOCK_WAIT_S)
        except asyncio.TimeoutError:
            raise _refuse(BUSY) from None
        try:
            # Checked and set under the lock every command takes.
            if self.recording():
                return {"recording": True, "already": True}
            if self._host is not None:
                await self._drop_host()
            await self._ensure_started(False, visible=True)
            rec = JarvisRecording(self._clock())
            with self._state:
                self._recording = rec
            await self.pump_recording()
            self._record_task = asyncio.get_running_loop().create_task(self._record_loop(rec))
            return {"recording": True, "already": False}
        finally:
            self._lock.release()

    def _on_recorded(self, rec: Any, payload: str) -> None:
        """One step from the binding: ``{"step", "url"}`` as JSON (untrusted:
        :class:`~iron_jarvis.browser.jarvis_recorder.JarvisRecording` keeps
        only a step's shape). Never raises."""
        try:
            sent = json.loads(payload)
        except (TypeError, ValueError):
            return
        if isinstance(sent, dict) and rec is self._recording and not rec.ended:
            rec.add_step(sent.get("step"), self._clock(), sent.get("url") or "")

    async def pump_recording(self) -> None:
        """BROWSER THREAD: one look at every page of the recording window:
        the recorder started in a new page, the page each shows, the steps
        that had no binding to go to. A window the person closed ends the
        recording ("The recording window was closed.")."""
        from .jarvis_recorder import ENDED_IDLE, ENDED_WINDOW

        with self._state:
            rec = self._recording
        if rec is None or rec.ended:
            return
        host = self._host
        if host is None or not host.alive() or not host.pages():
            rec.end(ENDED_WINDOW)
            if host is not None:
                await self._drop_host()
            return
        for page in list(host.pages()):
            try:
                got = await asyncio.wait_for(
                    host.record_pump(page, lambda payload, r=rec: self._on_recorded(r, payload)),
                    ACTION_TIMEOUT_S,
                )
            except Exception:  # noqa: BLE001 — a page mid-load: the next look
                continue
            now = self._clock()
            rec.add_page(got.get("url") or "", now)
            for sent in got.get("steps") or ():
                if isinstance(sent, dict):
                    rec.add_step(sent.get("step"), now, sent.get("url") or "")
            if got.get("idle"):
                rec.end(ENDED_IDLE)
        if rec.ended:
            # Ended by itself: the window the person saw goes (the steps stay
            # for Stop to take); the next task starts a browser of its own.
            await self._drop_host()

    async def _record_loop(self, rec: Any) -> None:
        try:
            while self._recording is rec and not rec.ended:
                await self.record_wait(RECORD_POLL_S)
                if self._recording is not rec or rec.ended:
                    return
                await self.pump_recording()
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 — the recording stays; Stop takes it
            logger.warning("the Jarvis browser's recording pump stopped", exc_info=True)

    async def stop_recording(self) -> dict[str, Any]:
        """End the recording: the last steps taken, the recorder stopped, the
        window closed. Returns ``{steps, dropped, ended}`` for the person's
        review (nothing is saved here), or ``{steps: [], none: True}`` when
        no recording was there."""
        if not self._thread.running():
            with self._state:
                rec, self._recording = self._recording, None
            return rec.result() if rec is not None else {"steps": [], "dropped": 0, "ended": "", "none": True}
        try:
            return await asyncio.wait_for(self._thread.run(self._stop_recording()), LOCK_WAIT_S + 30.0)
        except asyncio.TimeoutError:
            raise _refuse(BUSY) from None

    async def _stop_recording(self) -> dict[str, Any]:
        with self._state:
            rec = self._recording
        if rec is None:
            return {"steps": [], "dropped": 0, "ended": "", "none": True}
        task, self._record_task = self._record_task, None
        if task is not None:
            task.cancel()
        host = self._host
        if not rec.ended and host is not None and host.alive():
            await self.pump_recording()
            for page in list(host.pages()):
                try:
                    left = await asyncio.wait_for(host.record_stop(page), ACTION_TIMEOUT_S)
                except Exception:  # noqa: BLE001
                    continue
                now = self._clock()
                for sent in left or ():
                    if isinstance(sent, dict):
                        rec.add_step(sent.get("step"), now, sent.get("url") or "")
        with self._state:
            self._recording = None
        await self._drop_host()
        return rec.result()

    # -- the live view (never starts the browser) ------------------------------

    async def view(self) -> dict[str, Any]:
        """The latest picture of the tab in front and its SITE (scheme and
        host only, never the path, query or title). A fresh picture only when
        Edge is already running and free; never starts it and never counts as
        use (the idle close is unchanged)."""
        if self.connected and not self.window_open():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._thread.run(self._take_view()), 15.0)
        with self._state:
            row = dict(self._view)
        return {
            "running": self.connected,
            "window_open": self.window_open(),
            "site": str(row.get("site") or ""),
            "taken_at": row.get("taken_at"),
            "picture": row.get("picture") or "",
        }

    async def peek_tab(self, tab_id: Any = None) -> "tuple[int | None, str]":
        """07-a review (round 3): which tab a page action would act in (the
        one named, else the tab in front) and its address, for the look
        before a card and before the tool starts anything
        (``browser/tools._ActingTool._jarvis_look``). Never starts Edge and
        never counts as use. ``(None, "")`` when Edge is not running (or the
        window is open, whose refusal is read first).

        Raises:
            BrowserError: ``TAB_NOT_FOUND`` when Edge runs with no such tab
                (07-a review, round 4), and a refusal in :data:`NO_ANSWER`
                when the browser's thread did not answer in time: a call
                nobody could judge is refused, never asked about.
        """
        if not self.connected or self.window_open():
            return None, ""
        try:
            return await asyncio.wait_for(self._thread.run(self._peek(tab_id)), 5.0)
        except BrowserError:
            raise
        except Exception:  # noqa: BLE001 — cannot tell: refuse, never ask
            raise _refuse(NO_ANSWER) from None

    async def _peek(self, tab_id: Any) -> "tuple[int | None, str]":
        host = self._host
        if host is None:
            return None, ""
        self._sync_pages()
        wanted = self._front if tab_id is None else tab_id
        page = self._page_of(wanted)
        if page is None:
            raise BrowserError(BrowserErrorCode.TAB_NOT_FOUND, tab_id=tab_id if tab_id is not None else "active")
        return int(wanted), str(host.page_url(page) or "")

    async def _take_view(self) -> None:
        host = self._host
        if host is None or (self._lock is not None and self._lock.locked()):
            return
        page = self._page_of(self._front) if self._front is not None else None
        if page is None:
            return
        shot = await host.screenshot(page, jpeg=True)
        site = P.page_origin(host.page_url(page)) or ""
        with self._state:
            self._view = {
                "site": site,
                "taken_at": time.time(),
                "picture": "data:image/jpeg;base64," + base64.b64encode(shot).decode("ascii"),
            }

    # -- tabs (browser thread) -------------------------------------------------

    def _sync_pages(self) -> None:
        host = self._host
        pages = host.pages() if host is not None else []
        live = {id(p) for p in pages}
        for tab_id, page in list(self._ids.items()):
            if id(page) not in live:
                self._ids.pop(tab_id, None)
                self._page_ids.pop(id(page), None)
                if self._front == tab_id:
                    self._front = None
                self._tab_gone(tab_id)
        for page in pages:
            if id(page) not in self._page_ids:
                tab_id = self._next_id
                self._next_id += 1
                self._ids[tab_id] = page
                self._page_ids[id(page)] = tab_id
        if self._front is None and self._ids:
            self._front = max(self._ids)

    def _tab_gone(self, tab_id: int) -> None:
        for hook in (self.on_tab_removed, self.snapshot_invalidator):
            if hook is not None:
                with contextlib.suppress(Exception):
                    hook(tab_id)

    def _page_of(self, tab_id: Any) -> Any:
        try:
            return self._ids.get(int(tab_id))
        except (TypeError, ValueError):
            return None

    def _resolve(self, params: dict[str, Any]) -> tuple[int, Any]:
        self._sync_pages()
        wanted = params.get("tab_id")
        tab_id = self._front if wanted is None else wanted
        page = self._page_of(tab_id)
        if page is None:
            raise BrowserError(BrowserErrorCode.TAB_NOT_FOUND, tab_id=wanted if wanted is not None else "active")
        return int(tab_id), page

    async def _row(self, tab_id: int, page: Any) -> dict[str, Any]:
        host = self._host
        url = host.page_url(page)
        return {
            "id": tab_id,
            "window_id": 1,
            "title": await host.page_title(page),
            "url": url,
            "active": tab_id == self._front,
            "status": "complete",
            "supported": not P.unsupported_page_scheme(url),
        }

    async def _front_row(self) -> dict[str, Any]:
        tab_id, page = self._resolve({})
        row = await self._row(tab_id, page)
        self.active_tab = {"tab_id": tab_id, "id": tab_id, "url": row["url"]}
        return row

    async def _dispatch(self, method: str, params: dict[str, Any], limit: float) -> dict[str, Any]:
        host = self._host
        if method == P.METHOD_LIST_TABS:
            self._sync_pages()
            return {"tabs": [await self._row(i, p) for i, p in sorted(self._ids.items())]}
        if method == P.METHOD_ACTIVE_TAB:
            return await self._front_row()
        if method == P.METHOD_CREATE_TAB:
            page = await host.new_page()
            self._sync_pages()
            tab_id = self._page_ids[id(page)]
            if params.get("active", True):
                self._front = tab_id
            url = str(params.get("url") or "")
            if url:
                await self._goto(page, url, limit)
            row = await self._row(tab_id, page)
            return {"tab_id": tab_id, "url": row["url"], "title": row["title"]}
        tab_id, page = self._resolve(params)
        if method == P.METHOD_NAVIGATE:
            await self._goto(page, str(params.get("url") or ""), limit)
            row = await self._row(tab_id, page)
            self._invalidate(tab_id)
            return {"tab_id": tab_id, "url": row["url"], "title": row["title"], "page_version": 0, "status": "complete"}
        if method == P.METHOD_ACTIVATE_TAB:
            await host.bring_to_front(page)
            self._front = tab_id
            row = await self._row(tab_id, page)
            return {"tab_id": tab_id, "title": row["title"], "url": row["url"], "activated": True}
        if method == P.METHOD_CLOSE_TAB:
            await host.close_page(page)
            self._sync_pages()
            return {"tab_id": tab_id, "closed": True}
        if method == P.METHOD_SCREENSHOT:
            shot = await host.screenshot(page, jpeg=False)
            return {
                "tab_id": tab_id,
                "media_type": "image/png",
                "data_b64": base64.b64encode(shot).decode("ascii"),
                "full_page": False,
            }
        if method in (
            P.METHOD_READ_PAGE,
            P.METHOD_GET_ELEMENTS,
            P.METHOD_CLICK,
            P.METHOD_TYPE_TEXT,
            P.METHOD_PRESS_KEY,
            P.METHOD_SCROLL,
        ):
            # The tab id rides the call as the add-on's background sends it
            # (the reader echoes it in a snapshot); the answer is stamped
            # with OUR id below whatever the page said.
            wire = {**params, "tab_id": tab_id}
            reply = await host.page_call(page, method, wire)
            if not reply.get("ok"):
                failure = dict(reply.get("failure") or {})
                fmt = {k: v for k, v in dict(failure.get("fmt") or {}).items() if isinstance(k, str)}
                if fmt.get(SENSITIVE_FIELD_MARK):
                    # The page reader refused to type into a password or
                    # payment field (content/managed.ts): nothing was typed.
                    raise _refuse(NO_PASSWORDS)
                code = str(failure.get("code") or BrowserErrorCode.EXTENSION_ERROR.value)
                try:
                    known = BrowserErrorCode(code)
                except ValueError:
                    known = BrowserErrorCode.EXTENSION_ERROR
                    fmt = {"detail": f"the page reader said {code}"}
                raise BrowserError(known, **fmt)
            result = dict(reply.get("result") or {})
            result["tab_id"] = tab_id
            result.setdefault("url", host.page_url(page))
            return result
        raise BrowserError(BrowserErrorCode.EXTENSION_ERROR, detail=f"the Jarvis browser has no {method}")

    async def _goto(self, page: Any, url: str, limit: float) -> None:
        try:
            await self._host.goto(page, url, limit)
        except BrowserError:
            raise
        except Exception as exc:  # noqa: BLE001
            if "Timeout" in type(exc).__name__ or "timeout" in str(exc).lower():
                raise BrowserError(BrowserErrorCode.ACTION_TIMEOUT) from None
            raise BrowserError(BrowserErrorCode.NAVIGATION_FAILED, url=url) from None

    def _invalidate(self, tab_id: int) -> None:
        if self.snapshot_invalidator is not None:
            with contextlib.suppress(Exception):
                self.snapshot_invalidator(tab_id)

    # -- the profile -----------------------------------------------------------

    async def clear_site(self, host: str) -> bool:
        """Forget one site's cookies and saved site data in the kept profile
        (:meth:`EdgePageHost.clear_site`), for the card's Forget. Starts Edge
        (closed again after the idle minutes) when it is not running; refused
        while the sign-in window is open, because that window holds the
        profile. Returns True when done."""
        name = str(host or "").strip().lower().lstrip(".")
        if not name:
            return False
        if self.window_open():
            raise _refuse(WINDOW_OPEN)
        try:
            return bool(
                await asyncio.wait_for(
                    self._thread.run(self._clear_site(name)), START_TIMEOUT_S + HARD_EXTRA_S
                )
            )
        except asyncio.TimeoutError:
            raise BrowserError(BrowserErrorCode.ACTION_TIMEOUT) from None

    async def _clear_site(self, host: str) -> bool:
        if self._lock is None:
            self._lock = asyncio.Lock()
        try:
            await asyncio.wait_for(self._lock.acquire(), LOCK_WAIT_S)
        except asyncio.TimeoutError:
            raise _refuse(BUSY) from None
        try:
            await self._ensure_started()
            await self._host.clear_site(host)
            self._touch()
            return True
        finally:
            self._lock.release()


def remove_profile(home: "str | Path") -> None:
    """BLOCKING: delete the kept profile (every sign-in in it). Never raises."""
    shutil.rmtree(profile_of(home), ignore_errors=True)


__all__ = [
    "ACTION_TIMEOUT_S",
    "EdgePageHost",
    "FOLDER",
    "IDLE_CLOSE_S",
    "LOCAL_ONLY",
    "LOCAL_ONLY_OPEN_FIRST",
    "ManagedBackend",
    "NO_EDGE",
    "NO_READER",
    "WINDOW_OPEN",
    "folder_of",
    "profile_of",
    "reader_path",
]
