"""WHAT IRON JARVIS TOOK THE REQUEST TO NEED (intent-first release 2).

Beside each plain chat reply Iron Jarvis asks the reply's own model which of
its features the message needs (the setting "Feature lookup first",
``capability_search/route``). Before this release nothing about that step
was kept: when a pick got no place (a weak model's tool limit full, Local
only, a tool set to Never run) the reply was told nothing and the record kept
nothing, so the bug-icon report could not say what Iron Jarvis understood
(``docs/INTENT-FIRST-TOOLS-PLAN-2026-12-03.md``, findings 2 and 9).

Now each reply's usage row (``AgentRun.understood_json``, beside
``tools_sent_json``) keeps ONE small JSON record, read by the copied report
(``agents/fix_request_reply``) under the heading :data:`HEADING`:

* ``state``: ``off`` (the step did not run for this reply; ``why`` says
  which fact of the turn: ``route.why_not``), ``slow`` (still running when
  the reply ended), ``failed`` (no usable answer; ``why``: ``route.FAILED_*``),
  ``empty`` (it answered that the message needs none of the features),
  ``unasked`` (it read the message as asking for nothing; ``touched`` names
  what it touched on), ``answered`` (its picks reached the reply; ``used``:
  ``first`` before the first round, ``round`` at a tool round's end, ``end``
  when the reply ended on words) or ``late`` (it answered after the reply
  could still use it);
* ``picks``: for each pick its entry id, kind and tool, and ``got``:
  ``ready`` (a place, ready to use), ``asks`` (a place behind an approval
  card), ``none`` (no place; ``why`` is a code of ``join.WHY_CODES``),
  ``said`` (a page or a thing Iron Jarvis does not do, named to the model:
  nothing to join) or ``late``;
* ``unknown``: how many names of the answer are not on the list (a count);
* ``secs``: how long the call took;
* ``wait`` (intent-first release 4): what the reply's wait for the step did
  before it began: ``own`` (the reply's model is one of the user's own, so
  it waits longer), ``max`` (the most it would wait, seconds), ``secs`` (how
  long it waited) and ``in`` (the answer was in within it);
* ``gave_way`` (release 4): the tools the word rules had picked that gave
  their places to the step's picks (the step's picks go first).

FEATURE NAMES ONLY. Every value is an id from Iron Jarvis's own list of
features, a code of this module or of ``join``, a count or a time: never a
word of the user's message, never a word of the model's answer (a name that
is not on the list is counted, not kept: it may be anything, the user's
words included). The record is read when the row is written
(``chat_turn._sent_fields``), so it is the step as it stood when the reply
ended, and it survives a restart with the row.

A pick that gets no place is told to the model in the same reply
(``route.told_line``, ``join._with_untold``) as well as written here.
"""

from __future__ import annotations

import json
import re
from typing import Any

RECORD_VERSION = 1
#: The report's section heading (``agents/fix_request_reply``).
HEADING = "## What Iron Jarvis took the request to need"

STATE_OFF = "off"
STATE_SLOW = "slow"
STATE_FAILED = "failed"
STATE_EMPTY = "empty"
STATE_UNASKED = "unasked"
STATE_ANSWERED = "answered"
STATE_LATE = "late"
#: Where the answer reached the reply (``chat_turn.RouteFirst.when``).
USED_FIRST = "first"
USED_ROUND = "round"
USED_END = "end"
#: A pick of an answer that came too late to be used.
GOT_LATE = "late"

#: Bounds: a pick's id and tool, the picks kept, the count kept.
ID_CHARS = 80
MAX_KEPT = 16
MAX_UNKNOWN = 99
_SAFE = re.compile(r"[^A-Za-z0-9_.:/\-]")


def _id(value: Any) -> str:
    """An entry id or a code as the record keeps it: the characters an id of
    Iron Jarvis's own list is made of, bounded."""
    return _SAFE.sub("", str(value or ""))[:ID_CHARS]


class Understood:
    """One reply's understanding step, as the lane knows it: the routing
    call (``chat_turn.RouteFirst``) when it was started, else why it was not
    (``off``). Read once, when the reply's usage row is written."""

    def __init__(self) -> None:
        self.route: Any = None
        self.off: str = ""
        #: Intent-first release 3: the check before "I can't"
        #: (``cant_check.Look``) when it fired for this reply, and the picks
        #: it brought to the join (``route.Routed``) for their outcomes.
        self.cant: Any = None
        self.cant_routed: Any = None

    def record(self) -> "dict[str, Any]":
        """The record (module docstring). Never raises."""
        try:
            out = self._record()
        except Exception:  # noqa: BLE001 — a record never breaks a reply
            out = {"v": RECORD_VERSION, "state": STATE_FAILED, "why": "error"}
        try:
            cant = self._cant_record()
            if cant:
                out["cant"] = cant
        except Exception:  # noqa: BLE001
            pass
        return out

    def _cant_record(self) -> "dict[str, Any] | None":
        """Release 3: ``{"state": added | page | nothing | failed, "lang",
        "picks": [...] (as the routing picks are kept), "page": id}``. Feature
        names and codes only: never a word of the reply or of the user."""
        look = self.cant
        if look is None:
            return None
        from . import route as _route

        out: dict[str, Any] = {"state": _id(getattr(look, "state", "") or STATE_FAILED),
                               "lang": _id(getattr(look, "lang", "") or "en")}
        page = getattr(look, "page", None)
        if page is not None:
            out["page"] = _id(getattr(page, "id", ""))
        why = str(getattr(look, "why", "") or "")
        if why:
            out["why"] = _id(why)
        routed = self.cant_routed
        if routed is not None:
            picks: list[dict[str, Any]] = []
            for entry, tool, got, why_code in _route.outcomes(routed)[:MAX_KEPT]:
                if not got:
                    got, why_code = "none", "not_reached"
                pick = {"id": _id(getattr(entry, "id", "")), "kind": _id(getattr(entry, "kind", "")),
                        "got": _id(got)}
                if tool and tool != pick["id"]:
                    pick["tool"] = _id(tool)
                if why_code:
                    pick["why"] = _id(why_code)
                picks.append(pick)
            out["picks"] = picks
        return out

    def _record(self) -> "dict[str, Any]":
        from . import route as _route

        out: dict[str, Any] = {"v": RECORD_VERSION}
        first = self.route
        if first is None:
            out.update(state=STATE_OFF, why=_id(self.off or _route.OFF_ERROR))
            return out
        wait = _wait_record(getattr(first, "waited", None))
        if wait:
            out["wait"] = wait
        task = getattr(first, "task", None)
        if task is None or not task.done() or task.cancelled():
            out["state"] = STATE_SLOW
            return out
        try:
            routed = task.result()
        except BaseException:  # noqa: BLE001 — failed: no answer
            routed = None
        if routed is None:
            failed = (getattr(first, "why", None) or {}).get("failed") or _route.FAILED_ERROR
            out.update(state=STATE_FAILED, why=_id(failed))
            return out
        out["secs"] = round(max(0.0, float(getattr(routed, "seconds", 0.0) or 0.0)), 1)
        unknown = min(MAX_UNKNOWN, max(0, int(getattr(routed, "unknown", 0) or 0)))
        if unknown:
            out["unknown"] = unknown
        if not getattr(routed, "readable", True):
            out.update(state=STATE_FAILED, why=_route.FAILED_UNREADABLE)
            return out
        entries = list(getattr(routed, "entries", None) or ())
        if getattr(routed, "unasked", False):
            out["state"] = STATE_UNASKED
            out["touched"] = [_id(getattr(e, "id", "")) for e in entries[:MAX_KEPT]]
            return out
        if not entries:
            out["state"] = STATE_EMPTY
            return out
        used = str(getattr(first, "when", "") or "") if getattr(first, "used", False) else ""
        out["state"] = STATE_ANSWERED if used else STATE_LATE
        if used:
            out["used"] = _id(used)
        picks: list[dict[str, Any]] = []
        for entry, tool, got, why in _route.outcomes(routed)[:MAX_KEPT]:
            if not used:
                got, why = GOT_LATE, ""
            elif not got:
                # Its answer reached the reply, but the join that would have
                # taken it was not (the reply ended first).
                got, why = "none", "not_reached"
            pick = {"id": _id(getattr(entry, "id", "")), "kind": _id(getattr(entry, "kind", "")),
                    "got": _id(got)}
            if tool and tool != pick["id"]:
                pick["tool"] = _id(tool)
            if why:
                pick["why"] = _id(why)
            picks.append(pick)
        out["picks"] = picks
        gave = [_id(n) for n in (getattr(routed, "gave_way", None) or ())][:MAX_KEPT]
        if used and gave:
            out["gave_way"] = gave
        return out

    def to_json(self) -> "str | None":
        """The record as the row keeps it; None on any fault."""
        try:
            return json.dumps(self.record(), ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        except Exception:  # noqa: BLE001
            return None


def _wait_record(wait: Any) -> "dict[str, Any] | None":
    """Release 4: ``RouteFirst.waited`` as the record keeps it (numbers and
    flags only), or None when the reply did not wait for the step."""
    if not isinstance(wait, dict) or not wait:
        return None
    try:
        return {"own": bool(wait.get("own")), "max": round(max(0.0, float(wait.get("max") or 0.0)), 1),
                "secs": round(max(0.0, float(wait.get("secs") or 0.0)), 1), "in": bool(wait.get("in"))}
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# the report's words (PURE; the report is for the person fixing the app, so
# feature names appear here and nowhere on screen)
# --------------------------------------------------------------------------- #
OFF_WORDS = {
    "setting": "the setting Feature lookup first (or Feature lookup) is off",
    "not_plain": "this reply is not a plain chat reply (a coding session's, or one that takes no tools)",
    "low_trust": "the reply started at low trust",
    "auto_tools": "Auto tools is off for this chat",
    "no_turn": "the reply has no id to keep what was found under",
    "demo": "the demo model answers this chat",
    "short": "the message has too few words",
    "error": "the check whether to look it up failed",
    "surface": "this place (such as the browser sidebar) cannot use anything it would name",
    # Intent-first release 5: an agent run's reasons.
    "not_typed": "this run was not typed by the user (a schedule or goal made before it kept a list, the phone, "
                 "or another tool), so it is armed by the word rules alone",
    "helper": "this run is a coding session's helper, which works with the session's own tools",
}
FAILED_WORDS = {
    "no_words": "the message has no words of its own",
    "no_list": "there was no list of features to show it",
    "window": "the list of features does not fit this model's window",
    "timeout": "it did not answer in time and was stopped",
    "error": "the call failed",
    "demo": "the demo model answered it",
    "unreadable": "its answer held no list",
}
KIND_WORDS = {
    "tool": "tool",
    "setting": "setting",
    "secret": "private setting",
    "page": "page",
    "not_offered": "something Iron Jarvis does not do",
    # Intent-first release 7: a connected extension's tool.
    "extension_tool": "extension's tool",
}


def _got_words(pick: "dict[str, Any]") -> str:
    from .join import WHY_CODES

    got = str(pick.get("got") or "")
    if got == "ready":
        return "got a place, ready to use"
    if got == "asks":
        return "got a place: it asks first (an approval card when it is called)"
    if got == "said":
        return "named to the model as it is (nothing to join)"
    if got == GOT_LATE:
        return "not used (the answer came after the reply could use it)"
    if got == "none":
        why = str(pick.get("why") or "")
        return f"no place: {WHY_CODES.get(why, why or 'not recorded')}"
    return got or "not recorded"


def parse(raw: Any) -> "dict[str, Any] | None":
    """A row's ``understood_json`` as a record, or None (not recorded, or not
    a record this version can read)."""
    if raw is None:
        return None
    try:
        got = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    return got if isinstance(got, dict) and got.get("state") else None


#: Release 3: what the check before "I can't" found, by its state.
CANT_WORDS = {
    "added": "it brought what it has for the job and asked the model once more:",
    "page": "the job is done on a page, not by a tool, so the reply stands and the page's door is under it",
    "nothing": "nothing Iron Jarvis has does that job, so the reply stands as it was written",
    "failed": "the check could not finish just now, so the reply went on to the Feature lookup check, which may "
              "ask the model to look the job up",
}
#: Release 3 review round 2: a "nothing" says what really happened next, by
#: its reason (``cant_check.Look.why``). An unsure "nothing" does NOT stand
#: in for the look-first check (``cant_check.looked``): the reply goes on.
CANT_NOTHING_WORDS = {
    "unknown": CANT_WORDS["nothing"],
    "not_offered": "Iron Jarvis's own list says it does not do that job, so the reply stands as it was written",
    "no_place": "it has a feature for that job, but the feature could not be given in this chat, so the reply "
                "stands as it was written",
    "no_match": "its own list could not tell, so the reply went on to the Feature lookup check, which may ask "
                "the model to look the job up",
    "no_words": "there were no words to look up, so the reply went on to the Feature lookup check, which may "
                "ask the model to look the job up",
}


def cant_lines(rec: "dict[str, Any] | None", clean: Any = None) -> list[str]:
    """Release 3: the lines for the check before "I can't", or [] when it did
    not fire for this reply."""
    keep = clean if callable(clean) else (lambda v: str(v))
    cant = rec.get("cant") if isinstance(rec, dict) else None
    if not isinstance(cant, dict):
        return []
    state = str(cant.get("state") or "")
    words = CANT_WORDS.get(state, keep(state) or "not recorded")
    if state == "nothing":
        words = CANT_NOTHING_WORDS.get(str(cant.get("why") or "unknown"), words)
    head = "The reply ended by saying it could not do the job, so Iron Jarvis looked the job up itself: " + words
    if state == "page" and cant.get("page"):
        head += f" ({keep(cant.get('page'))})"
    lines = [head + ("" if head.endswith(":") else ".")]
    for n, pick in enumerate([p for p in (cant.get("picks") or []) if isinstance(p, dict)], start=1):
        name = keep(pick.get("id") or "")
        kind = KIND_WORDS.get(str(pick.get("kind") or ""), keep(pick.get("kind") or ""))
        via = keep(pick.get("tool") or "")
        what = f"{kind}, through {via}" if via else kind
        lines.append(f"{n}. {name} ({what}): {_got_words(pick)}.")
    return lines


def wait_lines(rec: "dict[str, Any] | None", clean: Any = None) -> list[str]:
    """Release 4: what the reply's wait for the step did, and which of the
    word rules' picks gave way to the step's, or [] when neither applies."""
    keep = clean if callable(clean) else (lambda v: str(v))
    if not isinstance(rec, dict):
        return []
    out: list[str] = []
    wait = rec.get("wait")
    if isinstance(wait, dict):
        most = wait.get("max")
        most_s = f"{most} s" if isinstance(most, (int, float)) else "a few seconds"
        if wait.get("own"):
            head = (f"The reply's model is one of your own, so the reply waited up to {most_s} for the "
                    "understanding step before it began: ")
        else:
            head = f"The reply waited up to {most_s} for the understanding step before it began: "
        if wait.get("in"):
            took = wait.get("secs")
            out.append(head + (f"it answered in time (after {took} s)." if isinstance(took, (int, float))
                               else "it answered in time."))
        else:
            out.append(head + "it had not answered by then, so the reply began on the word rules alone "
                       "and anything it named later could still join.")
    gave = [keep(g) for g in (rec.get("gave_way") or []) if g]
    if gave:
        noun = "tool" if len(gave) == 1 else "tools"
        out.append(f"What it named took the first places: {len(gave)} {noun} the word rules had picked "
                   f"gave way ({', '.join(gave)}).")
    return out


def report_lines(rec: "dict[str, Any] | None", clean: Any = None) -> list[str]:
    """The section's lines for one record (``clean`` masks each value the
    record holds, as the report cleans everything it prints). Release 3: the
    lines of the check before "I can't" follow, when it fired. Release 4: the
    wait and what gave way, when there was either."""
    lines = _report_lines(rec, clean)
    waited = wait_lines(rec, clean)
    if waited:
        lines = [*lines, "", *waited]
    extra = cant_lines(rec, clean)
    return [*lines, "", *extra] if extra else lines


def _report_lines(rec: "dict[str, Any] | None", clean: Any = None) -> list[str]:
    keep = clean if callable(clean) else (lambda v: str(v))
    if rec is None:
        return ["Not recorded: the reply's usage record does not say (it was made before Iron Jarvis kept this, "
                "or the reply was cut off before its record was written)."]
    state = str(rec.get("state") or "")
    why = str(rec.get("why") or "")
    secs = rec.get("secs")
    took = f" in {secs} s" if isinstance(secs, (int, float)) else ""
    unknown = rec.get("unknown")
    tail: list[str] = []
    if isinstance(unknown, int) and unknown > 0:
        noun = "name that is" if unknown == 1 else "names that are"
        tail.append(f"It also gave {unknown} {noun} not on Iron Jarvis's list of features (left out; such words "
                    "are never kept).")
    if state == STATE_OFF:
        return [f"The understanding step (Feature lookup first) did not run for this reply: "
                f"{OFF_WORDS.get(why, keep(why) or 'not recorded')}."]
    if state == STATE_SLOW:
        return ["The understanding step did not answer in time: it was still running when the reply ended, so "
                "nothing it named reached the reply."]
    if state == STATE_FAILED:
        return [f"The understanding step gave no answer that could be used: "
                f"{FAILED_WORDS.get(why, keep(why) or 'not recorded')}.", *tail]
    if state == STATE_EMPTY:
        return [f"The understanding step answered{took} that the request needs none of Iron Jarvis's features.",
                *tail]
    if state == STATE_UNASKED:
        touched = ", ".join(keep(t) for t in (rec.get("touched") or []) if t)
        return [f"The understanding step answered{took} that the request asks Iron Jarvis for nothing"
                + (f" (it only touches on: {touched})" if touched else "")
                + ", so nothing it named was offered to the reply.", *tail]
    used = str(rec.get("used") or "")
    if rec.get("kept") and state == STATE_ANSWERED:
        # Intent-first release 5: a schedule's or goal's run carries the list
        # the step named when the user described it (not asked again).
        head = (f"The understanding step answered{took} when the schedule or goal was described, and its list "
                "was kept for every run (it is not asked again on a run's task).")
    elif state == STATE_LATE:
        head = (f"The understanding step answered{took}, but only after the reply could use it: nothing it named "
                "reached the reply.")
    elif used == USED_FIRST:
        head = f"The understanding step answered{took}, before the reply began."
    elif used == USED_ROUND:
        head = f"The understanding step answered{took}, after the reply began: its picks joined at the end of a tool round."
    elif used == USED_END:
        head = (f"The understanding step answered{took}, after the reply began: its picks were looked at when the "
                "reply ended on words.")
    else:
        head = f"The understanding step answered{took}."
    lines = [head, ""]
    for n, pick in enumerate([p for p in (rec.get("picks") or []) if isinstance(p, dict)], start=1):
        name = keep(pick.get("id") or "")
        kind = KIND_WORDS.get(str(pick.get("kind") or ""), keep(pick.get("kind") or ""))
        via = keep(pick.get("tool") or "")
        what = f"{kind}, through {via}" if via else kind
        lines.append(f"{n}. {name} ({what}): {_got_words(pick)}.")
    if len(lines) == 2:
        lines.append("(no picks recorded)")
    if tail:
        lines += ["", *tail]
    return lines


__all__ = [
    "HEADING", "RECORD_VERSION", "Understood", "cant_lines", "parse", "report_lines", "wait_lines",
]
