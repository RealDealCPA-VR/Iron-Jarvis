"""WHAT YOUR OWN CODING TOOL REPORTS ABOUT ITS OWN PROTECTION (next leaps 29-e,
R5.22 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``; idea 29 "A sealed room for
night work"; choice D-29.4).

A Build › Code session's Session tab, and chat's ``coding_tool_protection``,
say what the session's tool ITSELF reported about the confinement of its
commands (which files they may change, whether they reach the network). It
is READ from the tool's own record, never guessed from the mode Iron Jarvis
asked for:

* **Codex** answers ``thread/start`` and ``thread/resume`` with its own
  ``sandbox`` (codex 0.157.0, recorded in
  ``tests/fixtures/build_app_v1409/codex_allow.json``:
  ``{"type": "dangerFullAccess"}``; the schema's other shapes are
  ``workspaceWrite`` {writableRoots, networkAccess}, ``readOnly`` and
  ``externalSandbox`` {networkAccess: "restricted" | "enabled"}). The driver
  puts :func:`from_codex`'s reading of THAT answer on the session's
  ``session`` event (:data:`KEY`); an answer with no ``sandbox`` is said as
  "did not say", never as off or on.
* **Claude Code, Pi, OpenCode, Grok and Antigravity** report nothing of the
  kind to Iron Jarvis (Claude Code's ``system/init`` carries its permission
  mode, which says when it ASKS, not where its commands reach), so their
  line says they do not report it (:data:`NOT_REPORTED`).

**The sealed room (D-29.4, "Not yet").** A coding tool runs in a sealed room
only with its sign-in inside the room, and the owner's answer is not yet:
:data:`RUNS_IN_ROOM` is EMPTY, so no Build › Code session is offered the
sealed room, and every one says so (:data:`ROOM_NOT_YET`) with where it IS
offered (a coding session in Chat › Code). The other half of that answer is
``sandbox/room_signin``: no coding tool's sign-in folder can be put into any
room, and ``service._ensure_process`` never starts a tool in a sealed room's
copy of a folder (what the room wrote would run on this PC through it).

Pure, but :func:`view` (reads the given events only). Never raises.
"""

from __future__ import annotations

import sys
from typing import Any, Iterable

#: The field on a ``session`` event that carries the tool's own report.
KEY = "protection"
#: The tools whose own record reports their confinement (see the module doc).
REPORTS: frozenset[str] = frozenset({"codex"})
#: D-29.4 ("Not yet"): the tools that run inside a sealed room. EMPTY until
#: the owner says yes for a tool (``tests/test_sealed_room_tools.py`` pins it).
RUNS_IN_ROOM: frozenset[str] = frozenset()

#: The kinds :func:`from_codex` reads (Codex's own ``sandbox.type``).
OFF = "off"
FOLDER = "folder"
READ_ONLY = "read_only"
OUTSIDE = "outside"
OTHER = "other"
_CODEX_KINDS: dict[str, str] = {
    "dangerFullAccess": OFF,
    "workspaceWrite": FOLDER,
    "readOnly": READ_ONLY,
    "externalSandbox": OUTSIDE,
}

# -- the words (VOCABULARY.md: "its own protection"; never sandbox) ---------- #
WORDS: dict[str, str] = {
    OFF: "{tool} reports that its own protection is off: its commands can reach your other files and the network.",
    FOLDER: "{tool} reports that its own protection lets its commands change files only in this folder{more}.",
    READ_ONLY: "{tool} reports that its own protection lets its commands change no files.",
    OUTSIDE: "{tool} reports that it runs inside a protection set up outside it, which Iron Jarvis cannot see.",
    OTHER: "{tool} reports its own protection in a way Iron Jarvis cannot read, so it is not said here.",
}
MORE_ONE = " and 1 other folder"
MORE_MANY = " and {n} other folders"
NET_NONE = "It reports no network for its commands."
NET_ON = "It reports that its commands can use the network."
NET_UNSAID = "It does not say whether its commands can use the network."
#: Measured (``hosted/codex.py``'s module doc, codex 0.157.0): on Windows a
#: command under Codex's own folder or read-only protection did not run.
WINDOWS_NOTE = ("On Windows, when Iron Jarvis measured it, Codex could not run a command with this "
                "protection on.")
UNSAID = "{tool}'s answer when this conversation opened did not say what its own protection is."
NOT_YET = "{tool} says what its own protection is when it starts. It shows after its next start."
NOT_REPORTED = "{tool} does not report its own protection to Iron Jarvis, so nothing is said about it here."
ROOM_NOT_YET = ("The sealed room is not offered for {tool} yet: {tool} would need its sign-in inside the room, "
                "and no sign-in goes into one. In Chat › Code, a coding session in a folder has it, under Sealed "
                "room in its ⋯ menu.")
#: Where the line was read from (the Session tab's title).
SOURCE = "Read from what {tool} itself said when this conversation opened."
#: Review of 29-e: the mode changed since the report, and the protection Iron
#: Jarvis now sends each reply differs from the one the tool answered (Codex's
#: ``sandboxPolicy`` goes with every ``turn/start``): the old report is not
#: said as current.
MODE_CHANGED = ("{tool} reported its own protection when this conversation opened, in {was}. The session is "
                "in {now} now, which gives {tool} a different protection, so that report is not said here. "
                "It shows after {tool}'s next start.")


def _label(harness: str) -> str:
    from .words import label

    return label(harness)


def from_codex(answer: Any) -> dict[str, Any]:
    """Codex's ``thread/start`` / ``thread/resume`` ANSWER read for its own
    ``sandbox`` — ``{"said": False}`` when the answer has none. Nothing else
    (never the mode Iron Jarvis asked for). Never raises."""
    try:
        if not isinstance(answer, dict) or "sandbox" not in answer:
            return {"said": False}
        sb = answer.get("sandbox")
        if not isinstance(sb, dict):
            return {"said": True, "kind": OTHER, "network": None, "more": 0}
        kind = _CODEX_KINDS.get(str(sb.get("type") or ""), OTHER)
        net = sb.get("networkAccess")
        network = True if net is True or net == "enabled" else False if net is False or net == "restricted" else None
        roots = sb.get("writableRoots")
        more = len([r for r in roots if isinstance(r, str) and r.strip()]) if isinstance(roots, list) else 0
        return {"said": True, "kind": kind, "network": network, "more": min(more, 99)}
    except Exception:  # noqa: BLE001 — a reading never breaks a session's start
        return {"said": True, "kind": OTHER, "network": None, "more": 0}


def _newest_event(events: Iterable[dict[str, Any]], harness: str) -> "dict[str, Any] | None":
    found: dict[str, Any] | None = None
    try:
        for ev in events:
            if (isinstance(ev, dict) and ev.get("type") == "session" and ev.get("harness") == harness
                    and isinstance(ev.get(KEY), dict)):
                found = ev
    except Exception:  # noqa: BLE001
        return None
    return found


def newest(events: Iterable[dict[str, Any]], harness: str) -> "dict[str, Any] | None":
    """The newest report ``harness`` put on a ``session`` event, or None."""
    ev = _newest_event(events, harness)
    return ev[KEY] if ev is not None else None


def _sent_for(harness: str, mode: Any) -> str:
    """The protection Iron Jarvis sends ``harness`` with each reply in
    ``mode`` (Codex: ``codex.MODES``' sandbox), or "" when unknown."""
    if harness != "codex":
        return ""
    from .codex import MODES

    got = MODES.get(str(mode or ""))
    return got[1] if got else ""


def mode_changed(harness: str, reported_in: Any, now: Any) -> bool:
    """Review of 29-e: does the session's mode NOW send the tool a different
    protection than the mode its report was given in? An unknown mode on
    either side counts as changed (never said as current on a guess). PURE."""
    if now is None:
        return False
    was_sent, now_sent = _sent_for(harness, reported_in), _sent_for(harness, now)
    return not was_sent or not now_sent or was_sent != now_sent


def _mode_words(mode: Any) -> str:
    from .claude import MODE_LABELS

    return MODE_LABELS.get(str(mode or ""), "another mode")


def words(rec: dict[str, Any], tool: str, platform: str = "") -> str:
    """One report in plain words (the tool named)."""
    kind = str(rec.get("kind") or OTHER)
    kind = kind if kind in WORDS else OTHER
    n = rec.get("more")
    n = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
    more = "" if not n else MORE_ONE if n == 1 else MORE_MANY.format(n=n)
    out = [WORDS[kind].format(tool=tool, more=more)]
    if kind in (FOLDER, READ_ONLY, OUTSIDE):
        net = rec.get("network")
        out.append(NET_NONE if net is False else NET_ON if net is True else NET_UNSAID)
    if kind in (FOLDER, READ_ONLY) and (platform or sys.platform) == "win32":
        out.append(WINDOWS_NOTE)
    return " ".join(out)


def view(harness: str, events: Iterable[dict[str, Any]], platform: str = "", mode: Any = None) -> dict[str, Any]:
    """The Session tab's ``overview.protection`` and chat's answer: ``known``
    (the tool reported it), ``line`` (its words), ``source``, ``kind``,
    ``in_room`` (always False under D-29.4) and ``sealed_room`` (why the room
    is not offered for this tool). ``events``: the session's, since its last
    switch of tool. ``mode``: the session's mode NOW (its row's); a report
    given in a mode that sends a different protection is not said as
    current (:data:`MODE_CHANGED`). Never raises."""
    tool = _label(harness)
    out: dict[str, Any] = {"known": False, "line": "", "source": "", "kind": "",
                           "in_room": harness in RUNS_IN_ROOM,
                           "sealed_room": "" if harness in RUNS_IN_ROOM else ROOM_NOT_YET.format(tool=tool)}
    try:
        if harness not in REPORTS:
            out["line"] = NOT_REPORTED.format(tool=tool)
            return out
        ev = _newest_event(events, harness)
        rec = ev[KEY] if ev is not None else None
        if rec is None:
            out["line"] = NOT_YET.format(tool=tool)
        elif mode_changed(harness, ev.get("mode"), mode):
            out["line"] = MODE_CHANGED.format(tool=tool, was=_mode_words(ev.get("mode")), now=_mode_words(mode))
        elif not rec.get("said"):
            out["line"] = UNSAID.format(tool=tool)
        else:
            out.update(known=True, kind=str(rec.get("kind") or OTHER), line=words(rec, tool, platform),
                       source=SOURCE.format(tool=tool))
    except Exception:  # noqa: BLE001 — a reading never breaks the tab
        out["line"] = NOT_YET.format(tool=tool)
    return out


__all__ = [
    "FOLDER", "KEY", "MODE_CHANGED", "NOT_REPORTED", "NOT_YET", "OFF", "OTHER", "OUTSIDE", "READ_ONLY", "REPORTS",
    "ROOM_NOT_YET", "RUNS_IN_ROOM", "UNSAID", "WORDS", "from_codex", "mode_changed", "newest", "view", "words",
]
