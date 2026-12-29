"""A FOLDER carries its own defaults for coding sessions started in it
(v1.426.0, Wave 6 lane B, E5 of ``docs/HARNESS-BUILD-AUDIT-2026-11-01.md``).

Every new coding session used to start on the app's default model, its
default reasoning level and "Ask first" — in every folder, however the user
always worked there. Now a folder can say what its NEW sessions start with,
for each of the two coding views:

* ``code`` — Chat › Code (Iron Jarvis's own coding sessions): ``provider`` +
  ``model`` (a row of the model menu), ``reasoning`` (a level of
  ``providers/reasoning``) and ``approval_mode`` (the permission chip).
* ``tool`` — Build › Code (the user's real Claude Code / Codex / …):
  ``harness`` (the tool), ``model`` and ``effort`` (the tool's own words) and
  ``mode`` (the tool's own permission mode).

STORED on ``BuildFolderRecord.defaults_json`` (additive; the reconciler adds
the column to an older database, and a row an older app wrote reads as no
defaults), keyed like the folder's display name and its team
(``harness/sessions.folder_key``: the folder the user PICKED — a branch
session's worktree never has its own). The display name and the team are
untouched by a save here.

USED by the two start composers only (``HarnessStartComposer`` /
``StartComposer``): when a session starts in the folder, a chip the user did
not touch shows the folder's value and the create carries it; a chip the
user picked wins; the words under the chips say which defaults are in use.
The create routes are NOT changed (an API caller gets exactly what it sends).

NEVER A FOLDER DEFAULT: "Don't ask" (Chat › Code's ``yolo``) and a Build ›
Code tool's Full access — each is chosen per session, on purpose, with its
own words or two presses; a folder that started every session that way would
take that choice away. Refused in words (400).

Every read and write is BLOCKING (SQLite) — the routes run them in
FastAPI's thread pool — and a read never raises (a bad row reads as none).
"""

from __future__ import annotations

import json
import re
from typing import Any

#: The two coding views a folder keeps defaults for.
VIEW_CODE = "code"
VIEW_TOOL = "tool"
VIEWS: tuple[str, ...] = (VIEW_CODE, VIEW_TOOL)

#: Chat › Code's postures a folder may start a session with (``yolo`` — "Don't
#: ask" — never; see the module doc).
CODE_POSTURES: tuple[str, ...] = ("always_ask", "approve_for_me", "accept_edits", "auto")
#: The Build › Code tools (``hosted/words.LABELS``).
TOOLS: tuple[str, ...] = ("claude-code", "codex", "pi", "opencode", "grok", "antigravity")
#: A Build › Code tool's modes a folder may start a session with (Full access
#: never; each tool still offers only its own — the composer checks).
TOOL_MODES: tuple[str, ...] = ("ask", "edits", "plan", "auto", "own")

NO_DONT_ASK = (
    "\"Don't ask\" is chosen per session, never as a folder's default — pick another "
    "approval level for new sessions here."
)
NO_FULL_ACCESS = (
    "Full access is chosen per session (two presses), never as a folder's default — pick "
    "another mode for new sessions here."
)
_WORD = re.compile(r"^[A-Za-z0-9_.:\[\]/@+-]{1,200}$")


class DefaultsRefused(ValueError):
    """A default the folder cannot keep (said in words; the route's 400)."""

    status = 400


def _ident(raw: Any, what: str, cap: int = 200) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > cap or not _WORD.match(text):
        raise DefaultsRefused(f"That {what} is not one Iron Jarvis knows.")
    return text


def clean_code(raw: Any) -> dict[str, str] | None:
    """Chat › Code's defaults, checked; None = nothing set (= clear)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise DefaultsRefused("Say the folder's defaults as model, reasoning and approval level.")
    from ..providers.reasoning import ALL_LEVELS

    provider = _ident(raw.get("provider"), "model")
    model = _ident(raw.get("model"), "model")
    if model and not provider:
        raise DefaultsRefused("A model needs the provider it runs on.")
    reasoning = str(raw.get("reasoning") or "").strip().lower()
    if reasoning and reasoning not in ALL_LEVELS:
        raise DefaultsRefused("That reasoning level is not one Iron Jarvis knows.")
    posture = str(raw.get("approval_mode") or "").strip()
    if posture == "yolo":
        raise DefaultsRefused(NO_DONT_ASK)
    if posture and posture not in CODE_POSTURES:
        raise DefaultsRefused("That approval level is not one Iron Jarvis knows.")
    out = {k: v for k, v in (("provider", provider), ("model", model), ("reasoning", reasoning),
                             ("approval_mode", posture)) if v}
    return out or None


def clean_tool(raw: Any) -> dict[str, str] | None:
    """Build › Code's defaults, checked; None = nothing set (= clear)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise DefaultsRefused("Say the folder's defaults as tool, model, effort and mode.")
    harness = str(raw.get("harness") or "").strip()
    if not harness:
        raise DefaultsRefused("Say which coding tool new sessions here start with.")
    if harness not in TOOLS:
        raise DefaultsRefused("That coding tool is not one Iron Jarvis knows.")
    model = _ident(raw.get("model"), "model")
    effort = _ident(raw.get("effort"), "effort", 40)
    mode = str(raw.get("mode") or "").strip()
    if mode == "full":
        raise DefaultsRefused(NO_FULL_ACCESS)
    if mode and mode not in TOOL_MODES and not _opencode_agent(harness, mode):
        raise DefaultsRefused("That mode is not one Iron Jarvis knows.")
    return {k: v for k, v in (("harness", harness), ("model", model), ("effort", effort), ("mode", mode)) if v}


def _opencode_agent(harness: str, mode: str) -> bool:
    """v1.441.0 (review): one of the user's own OpenCode agents
    (``agent:<name>``). The Code view offers it as a mode and its start box
    offers to keep the chosen mode as the folder's default — refusing it said
    "not one Iron Jarvis knows". The composer uses a kept mode only while the
    tool still lists it, as for every other mode."""
    if harness != "opencode":
        return False
    from ..hosted.opencode import agent_of

    return bool(agent_of(mode))


#: 22-b (R3.4, D-22.1): Build › Code's answer to "Work on a new branch in
#: this folder?", asked once per folder in the start box. ``{"work":
#: "branch"}`` = new sessions here start on their own branch (in their own
#: copy of the folder); ``{"work": "folder"}`` = in the folder directly, as
#: always. No answer kept = not asked yet (the start box offers it once).
VIEW_BRANCH = "branch"
BRANCH_WORK = ("branch", "folder")


def clean_branch(raw: Any) -> dict[str, str] | None:
    """The folder's answer, checked; None = nothing kept (= asked again)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise DefaultsRefused("Say whether new Build › Code sessions here start on a new branch.")
    work = str(raw.get("work") or "").strip()
    if not work and isinstance(raw.get("on"), bool):
        work = "branch" if raw["on"] else "folder"
    if work not in BRANCH_WORK:
        raise DefaultsRefused("Say whether new Build › Code sessions here start on a new branch.")
    return {"work": work}


#: 27-c (R5.18): the folder's PAGE — the local address its own dev server
#: serves, and the one command that starts it. Build › Code's before and
#: after pictures look at the address (the session's folder has no Browser
#: of its own); a night task's settle step starts the page from the task's
#: copy of the folder with the command, takes the after picture itself and
#: stops it (``harness/evidence_tools``). ``{"address", "start"?}``.
VIEW_PAGE = "page"
#: The longest start command kept (one line, as a check's).
PAGE_START_CHARS = 500
PAGE_REFUSED = (
    "Say the folder's page as an address on this PC (for example http://localhost:5173) and, if you "
    "like, the one command that starts it (for example npm run dev)."
)


#: H-25: an address of THIS PC on a port one of Iron Jarvis's own programs
#: answers on (:func:`app_ports`) is never the folder's page.
PAGE_OWN_APP = (
    "That address is one of Iron Jarvis's own programs on this PC (port {port}), never a folder's page: its "
    "picture would show Iron Jarvis itself, not the folder's work. Say the address the folder's own dev server "
    "serves (for example http://localhost:5173)."
)


def app_ports(config: Any = None) -> frozenset[int]:
    """H-25: the ports Iron Jarvis's own programs answer on, read from where
    the app keeps them: the daemon's and the dashboard's
    (``browser.risk.own_app_ports``: their defaults and every port the launch
    moved them to, ``IJ_DAEMON_PORT`` / ``IJ_DASHBOARD_PORT`` /
    ``IRONJARVIS_PORT``), the ports the phone's door never takes because they
    are the daemon's, the dashboard's and Iron-Proxy's
    (``phone.door.RESERVED_PORTS``), the door's usual port
    (``phone.door.DEFAULT_PORT``) and, given the app's settings ``config``,
    the port the user set for the door (``phone_port``, Settings ›
    Connections › Your phone; H-25 review). Never raises (what cannot be read
    adds nothing)."""
    ports: set[int] = set()
    try:
        from ..browser.risk import own_app_ports

        ports |= set(own_app_ports())
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..phone.door import DEFAULT_PORT, RESERVED_PORTS

        ports |= set(RESERVED_PORTS) | {int(DEFAULT_PORT)}
    except Exception:  # noqa: BLE001
        pass
    try:
        phone = getattr(config, "phone_port", None) if config is not None else None
        if phone is not None and not isinstance(phone, bool) and int(phone) > 0:
            ports.add(int(phone))
    except (TypeError, ValueError):
        pass
    return frozenset(ports)


def _this_pc(host: str) -> bool:
    """Is ``host`` a name of THIS PC's loopback (``localhost``, ``127.0.0.1``,
    ``::1`` or a ``.localhost`` name)? Pure."""
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _port_of(clean: str) -> int:
    """The port a page address names (80 / 443 when it names none). Pure;
    raises ``ValueError`` for one that is not a number."""
    from urllib.parse import urlsplit

    parts = urlsplit(clean)
    return int(parts.port or (443 if parts.scheme == "https" else 80))


def page_address(raw: Any, *, config: Any = None) -> str:
    """``raw`` as a page address of THIS PC (``localhost``, ``127.0.0.1``,
    ``::1`` or a ``.localhost`` name, http or https), "" for anything else —
    another computer's page is never the folder's page (a night picture of
    it would show something the task's copy did not serve), and neither is
    one of Iron Jarvis's own programs (H-25: :func:`app_ports`, on any of
    those names; ``config`` adds the port set for the phone). A ``.localhost``
    name is this PC's loopback under another name (the browser never asks
    the network for it): the same port as ``localhost``, the name sent to the
    folder's own dev server as the page's host. Pure but for reading which
    ports are the app's."""
    from urllib.parse import urlsplit

    from .preview import local_address

    clean = local_address(str(raw or "").strip())
    if not clean:
        return ""
    try:
        parts = urlsplit(clean)
        host = (parts.hostname or "").lower()
        port = _port_of(clean)  # a port that is not a number raises: refused
    except ValueError:
        return ""
    if not _this_pc(host):
        return ""
    if port in app_ports(config):
        return ""
    return clean


def _own_app_words(raw: Any, *, config: Any = None) -> str:
    """:data:`PAGE_OWN_APP` when ``raw`` is a page of this PC on one of Iron
    Jarvis's own ports, else "". Pure but for :func:`app_ports`.

    Checked directly on parsed ``urlsplit`` before ``preview.local_address``
    so C14-A13's control-plane refusal in ``local_address`` does not swallow
    H-25's plain port-specific refusal sentence."""
    from urllib.parse import urlsplit

    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    if parts.username or parts.password:
        return ""
    host = (parts.hostname or "").lower()
    if host == "0.0.0.0":
        if not parts.port:
            return ""
        host = "localhost"
    try:
        port = _port_of(text)
    except ValueError:
        return ""
    if _this_pc(host) and port in app_ports(config):
        return PAGE_OWN_APP.format(port=port)
    return ""


def page_start_problem(raw: Any) -> str:
    """Why the page's start command ``raw`` (as the user named it) is never
    kept, from the command ALONE, or "" (none named, or it passes). The one
    test :func:`clean_page` and the card's verdict
    (``records_build.BuildDefaultsSetTool.spend_check``) share. Pure."""
    start = str(raw or "")
    if len(start) > PAGE_START_CHARS or any(c in start for c in ("\n", "\r", "\x00")):
        return f"The page's start command must be one command on one line, at most {PAGE_START_CHARS} characters."
    start = " ".join(start.split())
    if not start:
        return ""
    # H-25: the start command runs by itself at night, so it is kept only when
    # the card can show it EXACTLY as it will run (one rule for every command
    # the user names, ``proof.why_not_shown_exactly``). A stored one that no
    # longer passes reads as no page: it never runs.
    from ..hosted.proof import why_not_shown_exactly

    return why_not_shown_exactly(start)


def clean_page(raw: Any, *, config: Any = None) -> dict[str, str] | None:
    """The folder's page, checked; None = nothing set (= clear). ``config``
    (the app's settings) adds the port set for the phone to the app's own."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise DefaultsRefused(PAGE_REFUSED)
    address = page_address(raw.get("address"), config=config)
    if not address:
        raise DefaultsRefused(_own_app_words(raw.get("address"), config=config) or PAGE_REFUSED)
    why = page_start_problem(raw.get("start"))
    if why:
        raise DefaultsRefused(why)
    start = " ".join(str(raw.get("start") or "").split())
    return {"address": address, **({"start": start} if start else {})}


CLEANERS = {VIEW_CODE: clean_code, VIEW_TOOL: clean_tool, VIEW_BRANCH: clean_branch, VIEW_PAGE: clean_page}
VIEWS = tuple(CLEANERS)


def read_page(engine: Any, folder: str, *, config: Any = None) -> "dict[str, str] | None":
    """27-c: the folder's page (:func:`clean_page`), or None. ``config``
    (the app's settings): a page on the port set for the phone is none.
    BLOCKING; never raises."""
    return read(engine, folder, config=config).get(VIEW_PAGE)


def _clean(view: str, value: Any, config: Any = None) -> "dict[str, str] | None":
    """``CLEANERS[view](value)``, the page's with the app's settings."""
    if view == VIEW_PAGE:
        return clean_page(value, config=config)
    return CLEANERS[view](value)


def _parse(raw: str, config: Any = None) -> dict[str, dict[str, str]]:
    """A stored row's defaults, re-checked (a hand-edited or older value that
    no longer passes is left out — never raised)."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    out: dict[str, dict[str, str]] = {}
    for view in CLEANERS:
        try:
            got = _clean(view, data.get(view), config) if isinstance(data, dict) else None
        except DefaultsRefused:
            got = None
        if got:
            out[view] = got
    return out


def read(engine: Any, folder: str, *, config: Any = None) -> dict[str, dict[str, str]]:
    """``{code?: {...}, tool?: {...}}`` for ``folder`` ({} = none); ``config``
    as :func:`read_page`. BLOCKING; never raises."""
    from .sessions import folder_key

    key = folder_key(folder)
    if not key or engine is None:
        return {}
    try:
        from ..core.db import session_scope
        from ..core.models import BuildFolderRecord

        with session_scope(engine) as db:
            row = db.get(BuildFolderRecord, key)
            raw = str(getattr(row, "defaults_json", "") or "") if row is not None else ""
        return _parse(raw, config)
    except Exception:  # noqa: BLE001 — a bad row reads as none
        return {}


def save(engine: Any, folder: str, view: str, value: Any, *, config: Any = None) -> dict[str, dict[str, str]]:
    """Save (or with None, clear) ``folder``'s defaults for ``view``; the
    other view's, the display name and the team are kept. Returns every
    default the folder now has. ``config`` (the app's settings): a page on
    the port set for the phone is refused. BLOCKING; raises
    :class:`DefaultsRefused`."""
    from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
    from ..core.ids import utcnow
    from ..core.models import BuildFolderRecord
    from .sessions import folder_key

    if view not in CLEANERS:
        raise DefaultsRefused("Say which coding view the defaults are for.")
    # (22-b: ``branch`` is Build › Code's answer about a new branch; it is
    # saved and cleared like a view, and the other two keep it.)
    key = folder_key(folder)
    if not key:
        raise DefaultsRefused("Say which folder the defaults are for.")
    clean = _clean(view, value, config)
    with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
        row = db.get(BuildFolderRecord, key)
        raw = str(getattr(row, "defaults_json", "") or "") if row is not None else ""
        current = _parse(raw)
        if clean:
            current[view] = clean
        else:
            current.pop(view, None)
        # 22-a: the folder's check after each reply rides the same row and is
        # kept as it is (``save_checks`` is its one writer).
        checks = _checks_of(raw)
        stored: dict[str, Any] = dict(current)
        if checks:
            stored[CHECKS_KEY] = checks
        # 29-a: the folder's sealed room answer rides the same row, kept.
        room = _room_of(raw)
        if room:
            stored[ROOM_KEY] = room
        if row is None:
            if not stored:
                return {}
            row = BuildFolderRecord(key=key, path=str(folder), name="")
        row.defaults_json = json.dumps(stored, sort_keys=True) if stored else ""
        row.updated_at = utcnow()
        db.add(row)
        db.commit()
    return current


# --------------------------------------------------------------------------- #
# 22-a (R1.9): the folder's check after each Build › Code reply
# --------------------------------------------------------------------------- #
#: Where it is kept in ``defaults_json`` (beside the two views, never one).
CHECKS_KEY = "checks"
#: The longest command kept (one line, as a ``plugins.toml`` check's).
CHECK_COMMAND_CHARS = 500
#: A check's time limit: the default and the most a folder may keep.
CHECK_TIMEOUT_S = 300
CHECK_TIMEOUT_MAX_S = 1800
#: Who chose: the card under a reply ("card"), a sentence in chat ("chat").
CHECK_SOURCES = ("card", "chat")


def clean_checks(raw: Any) -> "dict[str, Any] | None":
    """The folder's check, checked; None = nothing kept. ``{"off": True,
    "at": …}`` = the user said not to run tests after replies here;
    ``{"command", "confirmed_at", "timeout_s", "source"}`` = the user said
    yes to EXACTLY this command. Never raises: a value that does not pass
    reads as nothing kept."""
    if not isinstance(raw, dict):
        return None
    at = str(raw.get("at") or raw.get("confirmed_at") or "")[:40]
    if raw.get("off") is True:
        return {"off": True, "at": at}
    command = str(raw.get("command") or "")
    if (not command.strip() or len(command) > CHECK_COMMAND_CHARS or "\n" in command or "\r" in command
            or "\x00" in command or not at):
        return None
    from ..hosted.proof import why_not_shown_exactly

    if why_not_shown_exactly(command):
        # H-25: a command no card could show exactly as it runs is never
        # kept, and one kept before reads as nothing kept: it never runs.
        return None
    try:
        timeout = int(raw.get("timeout_s") or CHECK_TIMEOUT_S)
    except (TypeError, ValueError):
        timeout = CHECK_TIMEOUT_S
    timeout = max(1, min(timeout, CHECK_TIMEOUT_MAX_S))
    source = str(raw.get("source") or "card")
    return {"command": command, "confirmed_at": at, "timeout_s": timeout,
            "source": source if source in CHECK_SOURCES else "card"}


def _checks_of(raw: str) -> "dict[str, Any] | None":
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return None
    return clean_checks(data.get(CHECKS_KEY)) if isinstance(data, dict) else None


def read_checks(engine: Any, folder: str) -> "dict[str, Any] | None":
    """The folder's kept check (:func:`clean_checks`), or None. BLOCKING;
    never raises."""
    from .sessions import folder_key

    key = folder_key(folder)
    if not key or engine is None:
        return None
    try:
        from ..core.db import session_scope
        from ..core.models import BuildFolderRecord

        with session_scope(engine) as db:
            row = db.get(BuildFolderRecord, key)
            raw = str(getattr(row, "defaults_json", "") or "") if row is not None else ""
        return _checks_of(raw)
    except Exception:  # noqa: BLE001 — a bad row reads as none
        return None


def save_checks(engine: Any, folder: str, value: Any) -> "dict[str, Any] | None":
    """Keep (or with None, forget) the folder's check; the two views'
    defaults, the display name and the team are kept. Returns what is now
    kept. BLOCKING; raises :class:`DefaultsRefused` for a value that does
    not pass."""
    from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
    from ..core.ids import utcnow
    from ..core.models import BuildFolderRecord
    from .sessions import folder_key

    key = folder_key(folder)
    if not key:
        raise DefaultsRefused("Say which folder the check is for.")
    clean = clean_checks(value) if value is not None else None
    if value is not None and clean is None:
        from ..hosted.proof import why_not_shown_exactly

        command = str(value.get("command") or "") if isinstance(value, dict) else ""
        why = why_not_shown_exactly(command) if command.strip() and value.get("off") is not True else ""
        if why:
            raise DefaultsRefused(why)
        raise DefaultsRefused(
            "That check is not one Iron Jarvis can keep: one command on one line, at most "
            f"{CHECK_COMMAND_CHARS} characters."
        )
    with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
        row = db.get(BuildFolderRecord, key)
        raw = str(getattr(row, "defaults_json", "") or "") if row is not None else ""
        stored: dict[str, Any] = dict(_parse(raw))
        if clean:
            stored[CHECKS_KEY] = clean
        room = _room_of(raw)  # 29-a: kept as it is
        if room:
            stored[ROOM_KEY] = room
        if row is None:
            if not stored:
                return None
            row = BuildFolderRecord(key=key, path=str(folder), name="")
        row.defaults_json = json.dumps(stored, sort_keys=True) if stored else ""
        row.updated_at = utcnow()
        db.add(row)
        db.commit()
    return clean


# --------------------------------------------------------------------------- #
# 29-a (R3.9): the folder's sealed room for night tasks
# --------------------------------------------------------------------------- #
#: Where it is kept in ``defaults_json`` (beside the views and the check).
ROOM_KEY = "room"
#: The user's two answers on the card: set it up ("yes", with exactly the
#: image, install step and package folders the card showed) or not for this
#: folder ("no": its night tasks run as before, "not sealed").
ROOM_ANSWERS = ("yes", "no")
#: The longest install step kept (one line).
ROOM_PREPARE_CHARS = 500


def clean_room(raw: Any) -> "dict[str, Any] | None":
    """The folder's sealed-room answer, checked; None = not asked yet.
    ``{"answer": "no", "at"}`` or ``{"answer": "yes", "image", "prepare",
    "dep_paths", "at"}``. Never raises: a value that does not pass reads as
    not asked."""
    if not isinstance(raw, dict):
        return None
    at = str(raw.get("at") or "")[:40]
    answer = str(raw.get("answer") or "")
    if answer not in ROOM_ANSWERS or not at:
        return None
    if answer == "no":
        return {"answer": "no", "at": at}
    from ..sandbox.room import RoomRefused, check_dep_paths, check_image, check_ports

    prepare = str(raw.get("prepare") or "")
    if len(prepare) > ROOM_PREPARE_CHARS or any(c in prepare for c in ("\n", "\r", "\x00")):
        return None
    try:
        image = check_image(raw.get("image"))
        deps = check_dep_paths(raw.get("dep_paths") or [])
        # 29-b: the ports a SESSION's page door leads to (a night task's room
        # opens none); absent on an answer kept before 29-b.
        ports = check_ports(raw.get("ports") or [])
    except RoomRefused:
        return None
    out: dict[str, Any] = {"answer": "yes", "image": image, "prepare": prepare.strip(), "dep_paths": deps,
                           "at": at}
    if "ports" in raw:
        # Kept even when empty: an answer given since 29-b said its ports (none
        # is an answer); an answer kept before 29-b has no key, and the
        # session's setup step guesses them then (``sealed_session``).
        out["ports"] = ports
    return out


def _room_of(raw: str) -> "dict[str, Any] | None":
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return None
    return clean_room(data.get(ROOM_KEY)) if isinstance(data, dict) else None


def read_room(engine: Any, folder: str) -> "dict[str, Any] | None":
    """The folder's kept sealed-room answer (:func:`clean_room`), or None.
    BLOCKING; never raises."""
    from .sessions import folder_key

    key = folder_key(folder)
    if not key or engine is None:
        return None
    try:
        from ..core.db import session_scope
        from ..core.models import BuildFolderRecord

        with session_scope(engine) as db:
            row = db.get(BuildFolderRecord, key)
            raw = str(getattr(row, "defaults_json", "") or "") if row is not None else ""
        return _room_of(raw)
    except Exception:  # noqa: BLE001 — a bad row reads as not asked
        return None


def rooms_kept(engine: Any) -> "list[dict[str, Any]]":
    """Every folder with a sealed-room answer: ``[{folder, room}]``. BLOCKING;
    never raises."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import BuildFolderRecord

        with session_scope(engine) as db:
            rows = db.exec(select(BuildFolderRecord)).all()
            out = []
            for row in rows:
                room = _room_of(str(getattr(row, "defaults_json", "") or ""))
                if room:
                    out.append({"folder": str(row.path or row.key), "room": room})
        return out
    except Exception:  # noqa: BLE001
        return []


def save_room(engine: Any, folder: str, value: Any) -> "dict[str, Any] | None":
    """Keep (or with None, forget) the folder's sealed-room answer; every
    other default of the folder is kept. BLOCKING; raises
    :class:`DefaultsRefused` for a value that does not pass."""
    from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
    from ..core.ids import utcnow
    from ..core.models import BuildFolderRecord
    from .sessions import folder_key

    key = folder_key(folder)
    if not key:
        raise DefaultsRefused("Say which folder the sealed room is for.")
    clean = clean_room(value) if value is not None else None
    if value is not None and clean is None:
        raise DefaultsRefused(
            "That is not a sealed room Iron Jarvis can keep: an image name, one install command on "
            f"one line (at most {ROOM_PREPARE_CHARS} characters) and up to six package folders."
        )
    with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
        row = db.get(BuildFolderRecord, key)
        raw = str(getattr(row, "defaults_json", "") or "") if row is not None else ""
        stored: dict[str, Any] = dict(_parse(raw))
        checks = _checks_of(raw)
        if checks:
            stored[CHECKS_KEY] = checks
        if clean:
            stored[ROOM_KEY] = clean
        if row is None:
            if not stored:
                return None
            row = BuildFolderRecord(key=key, path=str(folder), name="")
        row.defaults_json = json.dumps(stored, sort_keys=True) if stored else ""
        row.updated_at = utcnow()
        db.add(row)
        db.commit()
    return clean
