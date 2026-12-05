"""THE SAME UNDERSTANDING WHEREVER WORK STARTS (intent-first release 5).

Release 4 (``capability_search/route``) asks the reply's own model, beside a
plain chat reply, which of Iron Jarvis's features the user's message needs,
and what it names takes the first places. Outside plain chat there was no
understanding step at all: an agent run, a schedule and a goal were armed by
the word rules alone (``agents/runtime.arm_for_task``; the plan's finding 11).

Now, with release 4's step and its rules (this module calls
``route.route_request``; it is not a second step):

* **An agent run the user typed** (the New task box, a chat's hand-off) gets
  the step once, when it starts, on the run's own model. The door keeps the
  user's OWN words for it (:data:`OWN_WORDS_OPTION`); the run's task may hold
  a recap of the chat the model wrote, so the task itself is never read.
* **A schedule or a goal** gets the step ONCE, when the user describes it,
  from the user's own words only (the page's box, or the chat reply's own
  step, which read only the user's message), and keeps that list with the
  schedule or goal (:data:`PAYLOAD_KEY`, ``GoalContractRecord.understood_json``).
  A run of it carries the list (:data:`STEP_TOOLS_OPTION`) and the step is
  NOT asked again: by then the task holds parts a model or a script wrote
  (an earlier job's result, a pre-run script's output, a goal's progress).
  A schedule or goal made before this release has no list: its runs arm on
  the word rules exactly as before.
* **Unchanged:** a message from the phone starts at low trust and gets no
  step; a coding session's helper uses the session's own tools; Local only
  is decided where it is today.

THE RULES (release 4's): only the user's own words go in (attachment lines
are taken out; a file's name never goes in); what it names grants nothing:
a pick joins a run only where the word rules could have armed it
(``tools/autoselect.AUTO_SAFE_TOOLS``, the read-only agents' tier gate, the
registry), and permissions and approval cards are decided where they are
today; a failed or slow step never fails a run (the word rules stay the
floor). The picks are recorded in the run's usage row
(``AgentRun.understood_json``, release 2's record) for the copied report.
"""

from __future__ import annotations

import asyncio
import re
import time
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

from ..core.logging import get_logger

log = get_logger(__name__)

#: The run option the doors keep the user's OWN words in (the words the step
#: reads for a typed run). Set by ``POST /sessions``, ``POST /agents/{name}/
#: spawn`` and a chat's hand-off; a continue keeps the newest message.
OWN_WORDS_OPTION = "own_words"
#: The run option a schedule's or a goal's stored list rides in
#: (``{"tools": [...], "record": {...}}``). Present = the step is not asked.
STEP_TOOLS_OPTION = "step_tools"
#: The schedule payload key the stored list lives under.
PAYLOAD_KEY = "understood"

#: How long a run's start waits for the step, at most. A step that has not
#: answered by then leaves the run on the word rules (it is not waited for
#: again). Injectable for tests (module attribute).
RUN_STEP_WAIT_S = 10.0
#: How long saving a schedule or a goal waits for the step, at most.
SAVE_STEP_WAIT_S = 10.0
#: The most picks kept with a schedule or goal (bounded record).
MAX_KEPT_TOOLS = 16

#: Origins whose run was typed by the user (with the own words the door
#: kept): the New task box (unattributed) and a chat's hand-off.
TYPED_ORIGINS = frozenset({"", "chat"})

#: Why a run got no step (the record's ``why``; ``understood.OFF_WORDS``).
OFF_NOT_TYPED = "not_typed"
OFF_LOW_TRUST = "low_trust"
OFF_HELPER = "helper"

#: A record's state for a run that carried a schedule's or goal's list.
STATE_KEPT = "kept"

#: Attachment lines the doors add to a task (the chat page's "Attached file:
#: <path>", the New task box's "(Attached file at <path>)"): a file's name
#: never goes to the step.
_ATTACHED = re.compile(r"\(Attached file at [^)\n]*\)|^\s*Attached file:.*$", re.MULTILINE)
_SAFE = re.compile(r"[^A-Za-z0-9_.:/\-]")

#: Intent-first release 5: the chat reply's own step (``chat_turn.RouteFirst``)
#: as the turn's code sees it, so a schedule or goal made from that chat keeps
#: what the step read in the USER's message (never the model's task text).
#: Set by ``chat_turn.start_route_first`` (both chat lanes call it).
CHAT_STEP: "ContextVar[Any]" = ContextVar("ij_chat_understanding_step", default=None)


def own_words(text: Any) -> str:
    """*text* as the step may read it: attachment lines taken out, spaces
    tidied, at most ``route.MESSAGE_CHARS`` characters. "" for no words."""
    from .route import MESSAGE_CHARS

    if not isinstance(text, str):
        return ""
    cleaned = _ATTACHED.sub(" ", text)
    return " ".join(cleaned.split())[:MESSAGE_CHARS]


def _id(value: Any) -> str:
    return _SAFE.sub("", str(value or ""))[:80]


def _body(words: str) -> Any:
    """The shape ``route.route_request`` reads: one user message, no earlier
    messages, no files, no folder."""
    return SimpleNamespace(messages=[{"role": "user", "content": words}], attachments=[], thread_files=[],
                           workspace_dir="")


def step_off(platform: Any) -> str:
    """"" when the step may run on this install (release 4's settings: both
    Feature lookup switches on), else ``route.OFF_SETTING``. Never raises."""
    from .route import OFF_ERROR, OFF_SETTING

    try:
        config = getattr(platform, "config", None)
        if not (getattr(config, "capability_search", False) and getattr(config, "capability_route", False)):
            return OFF_SETTING
        return ""
    except Exception:  # noqa: BLE001
        return OFF_ERROR


async def understand(platform: Any, words: Any, provider: Any = None, model: Any = None, *,
                     max_tools: Any = None, wait_s: "float | None" = None) -> "tuple[Any, dict]":
    """Release 4's step on *words* (the user's own), on *provider*/*model*
    (None = the configured default, as a run resolves it): ``(Routed or
    None, record)``. Bounded by *wait_s* (:data:`RUN_STEP_WAIT_S` when None).
    Never raises (a cancel passes through); a failure answers None and a
    ``failed`` (or ``off``) record."""
    from . import route as _route

    started = time.perf_counter()
    off = step_off(platform)
    if off:
        return None, {"v": 1, "state": "off", "why": off}
    text = own_words(words)
    if not _route.enough_words(text):
        return None, {"v": 1, "state": "off", "why": _route.OFF_SHORT}
    asked = str(provider or getattr(getattr(platform, "config", None), "default_provider", "") or "")
    if asked.strip().lower() == "mock":
        return None, {"v": 1, "state": "off", "why": _route.OFF_DEMO}
    why: dict = {}
    limit = _route.pick_limit(max_tools)
    try:
        routed = await asyncio.wait_for(
            _route.route_request(SimpleNamespace(platform=platform), _body(text), str(provider or ""),
                                 str(model or ""), why=why, limit=limit),
            timeout=float(RUN_STEP_WAIT_S if wait_s is None else wait_s),
        )
    except asyncio.CancelledError:
        raise
    except (TimeoutError, asyncio.TimeoutError):
        return None, {"v": 1, "state": "slow", "secs": round(time.perf_counter() - started, 1)}
    except Exception:  # noqa: BLE001 — a failed step leaves the word rules
        log.debug("task understanding step failed", exc_info=True)
        return None, {"v": 1, "state": "failed", "why": _route.FAILED_ERROR}
    return routed, routed_record(routed, why)


def routed_record(routed: Any, why: "dict | None" = None) -> "dict[str, Any]":
    """What the step answered, as release 2's record keeps it (feature names
    and codes only; the picks' ``got`` is filled when the run is armed:
    :func:`run_record`). Never raises."""
    try:
        from . import route as _route

        out: dict[str, Any] = {"v": 1}
        if routed is None:
            out.update(state="failed", why=_id((why or {}).get("failed") or _route.FAILED_ERROR))
            return out
        out["secs"] = round(max(0.0, float(getattr(routed, "seconds", 0.0) or 0.0)), 1)
        unknown = int(getattr(routed, "unknown", 0) or 0)
        if unknown > 0:
            out["unknown"] = min(99, unknown)
        if not getattr(routed, "readable", True):
            out.update(state="failed", why=_route.FAILED_UNREADABLE)
            return out
        entries = list(getattr(routed, "entries", None) or ())
        if getattr(routed, "unasked", False):
            out["state"] = "unasked"
            out["touched"] = [_id(getattr(e, "id", "")) for e in entries[:MAX_KEPT_TOOLS]]
            return out
        if not entries:
            out["state"] = "empty"
            return out
        out["state"] = "answered"
        out["used"] = "first"
        picks = []
        for entry in entries[:MAX_KEPT_TOOLS]:
            pick = {"id": _id(getattr(entry, "id", "")), "kind": _id(getattr(entry, "kind", ""))}
            tool = _route.pick_tool(entry)
            if tool and tool != pick["id"]:
                pick["tool"] = _id(tool)
            pick["got"] = "said" if not tool else ""
            picks.append(pick)
        out["picks"] = picks
        return out
    except Exception:  # noqa: BLE001
        return {"v": 1, "state": "failed", "why": "error"}


def tools_of(routed: Any) -> list[str]:
    """The tools a step's answer names (a page or a thing Iron Jarvis does
    not do names none), each once, in its order; [] for no answer, an
    "asks for nothing" answer or an unreadable one."""
    from . import route as _route

    if routed is None or getattr(routed, "unasked", False) or not getattr(routed, "readable", True):
        return []
    out: list[str] = []
    for entry in getattr(routed, "entries", None) or ():
        tool = _route.pick_tool(entry)
        if tool and tool not in out:
            out.append(tool)
    return out[:MAX_KEPT_TOOLS]


def kept_list(tools: Any, record: Any) -> "dict[str, Any] | None":
    """What a schedule or goal keeps: ``{"tools", "record"}``, or None when
    the step gave no answer that could be used (nothing is kept: its runs
    arm on the word rules, and the step is not asked again)."""
    rec = record if isinstance(record, dict) else {}
    if rec.get("state") not in ("answered", "empty", "unasked"):
        return None
    names = [_id(t) for t in (tools or []) if isinstance(t, str) and _id(t)][:MAX_KEPT_TOOLS]
    return {"tools": names, "record": rec}


def stored(value: Any) -> "dict[str, Any] | None":
    """A kept list read back (a schedule's payload key, a goal's column, a
    run's option), or None when there is none or it cannot be read."""
    import json

    got = value
    if isinstance(got, str):
        if not got.strip():
            return None
        try:
            got = json.loads(got)
        except (TypeError, ValueError):
            return None
    if not isinstance(got, dict) or not isinstance(got.get("tools"), list):
        return None
    names = [_id(t) for t in got["tools"] if isinstance(t, str) and _id(t)][:MAX_KEPT_TOOLS]
    rec = got.get("record") if isinstance(got.get("record"), dict) else {}
    return {"tools": names, "record": rec}


def scrub(payload: Any) -> Any:
    """A schedule payload as a page, an API caller or a model sent it, with
    any kept list taken out: only the step writes one. Returns *payload*
    (a dict is changed in place)."""
    if isinstance(payload, dict):
        payload.pop(PAYLOAD_KEY, None)
    return payload


def chat_step_list(ctx: Any) -> "dict[str, Any] | None":
    """The kept list from the chat reply's OWN step (``CHAT_STEP``), for a
    schedule or goal made by a tool in that reply; None when the call is
    not a plain chat reply's, or the step had not answered usably. The step
    read only the user's message, never the model's task text."""
    try:
        if str(getattr(ctx, "session_id", "") or "") != "chat":
            return None
        first = CHAT_STEP.get()
        task = getattr(first, "task", None)
        if task is None or not task.done() or task.cancelled():
            return None
        routed = task.result()
        if routed is None or not getattr(routed, "step", False):
            return None
        return kept_list(tools_of(routed), routed_record(routed))
    except Exception:  # noqa: BLE001
        return None


def door_words(body: Any) -> "dict[str, str]":
    """The run option a door keeps for the step: ``{OWN_WORDS_OPTION:
    words}``, or ``{}``. The body's ``own_words`` when sent (a chat's
    hand-off: its task holds a recap the model wrote); else the task itself
    only for an UNATTRIBUTED run (the New task box, where the whole task is
    what the user typed). A run another surface asserts (``origin``) keeps
    none unless it sent its own words. Never raises."""
    try:
        sent = own_words(getattr(body, "own_words", ""))
        if not sent and getattr(body, "origin", None) in (None, ""):
            sent = own_words(getattr(body, "task", ""))
        return {OWN_WORDS_OPTION: sent} if sent else {}
    except Exception:  # noqa: BLE001
        return {}


def run_words(session: Any) -> "tuple[str, str]":
    """``(the user's own words for a run's step, "")``, or ``("", why)``
    when the run gets no step: a coding session's helper, a run at low
    trust (the phone's), or a run that was not typed by the user (a
    schedule's, a goal's, the phone's, another tool's, a hand-off with no
    own words kept). Facts of the run only. Never raises."""
    try:
        from ..harness.helpers import HELPER_ORIGIN
        from ..scheduling.knobs import session_options

        origin = str(getattr(session, "origin", "") or "")
        if origin == HELPER_ORIGIN:
            return "", OFF_HELPER
        if str(getattr(session, "trust", "") or "").strip().lower() == "low":
            return "", OFF_LOW_TRUST
        if origin not in TYPED_ORIGINS:
            return "", OFF_NOT_TYPED
        words = own_words(session_options(session).get(OWN_WORDS_OPTION))
        if not words:
            return "", OFF_NOT_TYPED
        return words, ""
    except Exception:  # noqa: BLE001
        return "", "error"


def run_record(record: "dict[str, Any] | None", picked: "list[str]", armed: "list[str]",
               roster: "list[str]") -> "dict[str, Any] | None":
    """Release 2's record for a run, with each pick's outcome: ``ready`` when
    the run holds the tool, else ``none`` and why (``not_needed`` for one
    the run's own tools already hold is ``already``; one the word rules
    could never arm here, or that did not fit, ``places``). Never raises."""
    if not isinstance(record, dict):
        return None
    try:
        out = dict(record)
        holds = set(armed or ())
        had = set(roster or ())
        picks = []
        for pick in out.get("picks") or []:
            if not isinstance(pick, dict):
                continue
            pick = dict(pick)
            tool = str(pick.get("tool") or pick.get("id") or "")
            if pick.get("got") == "said":
                picks.append(pick)
                continue
            if tool in had:
                pick["got"] = "ready"
                pick["why"] = "already"
            elif tool in holds:
                pick["got"] = "ready"
            else:
                pick["got"] = "none"
                pick["why"] = "places"
            picks.append(pick)
        if "picks" in out:
            out["picks"] = picks
        return out
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "CHAT_STEP", "OWN_WORDS_OPTION", "PAYLOAD_KEY", "RUN_STEP_WAIT_S", "STEP_TOOLS_OPTION",
    "chat_step_list", "kept_list", "own_words", "run_record", "run_words", "scrub", "stored",
    "tools_of", "understand",
]
