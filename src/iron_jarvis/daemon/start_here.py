"""BIG TASKS START INSIDE THE CHAT, AS A LIVE CARD (idea 39, phase 39-b).

A long request of several pieces of work, or a request to build software,
used to get ONE link out of the chat (the team's objective composer, Chat ›
Code). The same offer now also carries ``start`` ({kind, request_turn}); the
page draws "Start it here" (or "Start a coding session here") as the main
button beside the old link, and NOTHING starts until it is pressed. The press
sends the user's OWN message (never the model's words) to the door that makes
the work:

* ``POST /missions`` with ``chat_thread_id`` (an objective for the team):
  the run carries the chat (``options.chat_thread_id``), so its asks show in
  that chat (``core/approvals.run_place``) and its result comes home through
  the existing finalizers as ONE line (``agents/chat_delivery``);
* ``POST /build/sessions`` with ``chat_thread_id`` and ``first_message`` (a
  coding session): the session starts its first turn with those words, and
  when the turn ends its reply comes home as one report
  (:func:`coding_reply_hook`, kind ``coding_session``).

Either door writes the CARD's line into the chat (:func:`card_line`):
``{role: "assistant", content, liveRun: {kind, id, turn?, fromTurn?}}``. The
page draws a ``liveRun`` line as the live card (``components/chat/
LiveRunCard``), so a reload or another window finds it. Its ``content`` is
Iron Jarvis's own sentence (composed here, never a model's), which is what the
model reads in the chat's history. A second press for the same request (two
windows, a double click) gets the first one back (:func:`card_from_turn`, and
the mission door's ``hand_off_guard``), never a second run.

Never offered in a Local only chat for an objective (an objective runs on the
default model), never on the phone (the offers are a plain chat turn's only).
"""

from __future__ import annotations

import json
from typing import Any

from ..core.logging import get_logger

log = get_logger(__name__)

#: The two kinds of work that start here.
START_OBJECTIVE = "objective"
START_CODING = "coding"
START_KINDS: tuple[str, ...] = (START_OBJECTIVE, START_CODING)

#: The card line's key (``chat_append.LINE_KEYS``).
LIVE_RUN_KEY = "liveRun"

#: The card line's words (what the model reads in the chat's history).
CARD_WORDS: dict[str, str] = {
    START_OBJECTIVE: (
        "I gave this to the team as an objective, here in this chat. Its card shows "
        "what the team is doing; the result will appear here when it ends."
    ),
    START_CODING: (
        "I started a coding session for this, here in this chat. Its card shows the "
        "reply being worked on; the reply will appear here when it ends."
    ),
}

#: Refusals, in words.
NO_CHAT_WORDS = "The chat this was asked in could not be found, so nothing was started."
LOCAL_ONLY_WORDS = (
    "This chat is Local only, and a team objective runs on your default model, "
    "so it was not started. Turn Local only off for this chat, or ask here instead."
)

#: The words a coding turn's ending is said with on its report (the turn's
#: own recorded status, never the model's closing words).
CODING_ENDINGS: dict[str, tuple[str, str]] = {
    "done": ("Done", ""),
    "error": ("Failed", "The reply did not finish."),
    "stopped": ("Stopped", "The reply was stopped."),
    "interrupted": ("Stopped", "Iron Jarvis stopped while the reply was being written."),
}


def offer_start(kind: str, body: Any) -> "dict[str, str] | None":
    """The ``start`` a chat offer's door carries: ``{kind, request_turn}``
    (the turn whose request the press sends, the page's ``turnId``). None for
    an unknown kind. Pure; never raises."""
    if kind not in START_KINDS:
        return None
    turn = " ".join(str(getattr(body, "turn_id", "") or "").split())[:200]
    return {"kind": kind, "request_turn": turn}


def card_line(kind: str, run_id: str, *, turn: str = "", from_turn: str = "") -> "dict[str, Any] | None":
    """The card's ONE chat line, or None for an unknown kind or no run. Pure."""
    rid = str(run_id or "").strip()
    if kind not in START_KINDS or not rid:
        return None
    live: dict[str, str] = {"kind": kind, "id": rid}
    if str(turn or "").strip():
        live["turn"] = str(turn).strip()
    if str(from_turn or "").strip():
        live["fromTurn"] = str(from_turn).strip()[:200]
    return {"role": "assistant", "content": CARD_WORDS[kind], LIVE_RUN_KEY: live}


def live_run_of(line: Any) -> "dict[str, str] | None":
    """A chat line's card (``liveRun``), shape-checked, or None. Pure."""
    raw = line.get(LIVE_RUN_KEY) if isinstance(line, dict) else None
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "")
    rid = str(raw.get("id") or "").strip()
    if kind not in START_KINDS or not rid:
        return None
    out = {"kind": kind, "id": rid}
    for k in ("turn", "fromTurn"):
        v = str(raw.get(k) or "").strip()
        if v:
            out[k] = v
    return out


def card_from_turn(engine: Any, thread_id: str, kind: str, from_turn: str) -> "dict[str, str] | None":
    """The card a press for request turn ``from_turn`` already wrote into the
    chat ``thread_id`` (newest first), or None. BLOCKING; never raises."""
    turn = str(from_turn or "").strip()
    tid = str(thread_id or "").strip()
    if not turn or not tid or engine is None:
        return None
    try:
        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord

        with session_scope(engine) as db:
            row = db.get(ChatThreadRecord, tid)
            raw = getattr(row, "messages_json", "") if row is not None else ""
        msgs = json.loads(raw or "[]")
        for m in reversed(msgs if isinstance(msgs, list) else []):
            live = live_run_of(m)
            if live and live["kind"] == kind and live.get("fromTurn") == turn:
                return live
    except Exception:  # noqa: BLE001 — unreadable: no earlier press is known
        log.debug("could not read chat %s for an earlier start", tid, exc_info=True)
    return None


def write_card(platform: Any, thread_id: str, line: dict[str, Any]) -> dict[str, Any]:
    """Append the card's line to the chat. BLOCKING; never raises."""
    try:
        from . import chat_append as _chat_append

        return _chat_append.append_to_chat_thread(
            platform.engine, thread_id, [line], event_bus=getattr(platform, "event_bus", None),
            who="start_here",
        )
    except Exception as exc:  # noqa: BLE001 — the run still goes; its result still comes home
        log.exception("could not write the live card into chat %s", thread_id)
        return {"ok": False, "why": f"could not write: {type(exc).__name__}"}


def coding_report(
    session_id: str, name: str, turn_id: str, status: str, frames: Any, *, words_home: bool = False,
) -> dict[str, Any]:
    """The report a coding session started from a chat writes there when its
    first reply ends (``chat_delivery.report_to_chat``'s shape). The words
    are the reply's own (``durable_turns.reply_line`` from the turn's frames,
    fenced in the next turn's history as a report); the ending is the turn's
    RECORDED status. ``words_home``: the reply ran Local only and the chat is
    not Local only (any more), so the report keeps its badge, reason and link
    but says ``chat_delivery.LOCAL_ONLY_RUN_WORDS`` instead of the reply's
    words and names no files (the rule of a Local only rule run or night
    task reporting into such a chat), under the key ``coding-home:<turn>``
    so the live card never says the reply is below. Pure; never raises."""
    from ..agents.chat_delivery import LOCAL_ONLY_RUN_WORDS
    from .durable_turns import reply_line

    said, reason = CODING_ENDINGS.get(str(status or ""), ("Stopped", "The reply did not finish."))
    line = reply_line(turn_id, frames if isinstance(frames, list) else [], str(status or "")) or {}
    words = str(line.get("content") or "").strip()
    report: dict[str, Any] = {
        "kind": "coding_session",
        "name": name,
        "id": session_id,
        "href": f"/chat?view=code&session={session_id}",
        "outcome": said,
        "reason": reason,
        "words": LOCAL_ONLY_RUN_WORDS if words_home else words,
        # A kept-home report is keyed apart (39-b review): the card looks for
        # ``coding:<turn>`` to say the reply is "below", and here it is not.
        "key": f"coding-home:{turn_id}" if words_home else f"coding:{turn_id}",
    }
    docs = line.get("documents")
    if not words_home and isinstance(docs, list) and docs:
        report["documents"] = [str(p) for p in docs if p]
    return report


def turn_ran_local_only(engine: Any, session_id: str, turn_id: str) -> bool:
    """Did the coding session's turn ``turn_id`` run Local only: its question
    line says so (``localOnly``, written BEFORE the turn starts, whatever
    switched it on), or the session is Local only now? BLOCKING; never
    raises (False when the session cannot be read; the caller also passes
    what it knew when it started the turn)."""
    sid = str(session_id or "").strip()
    if not sid or engine is None:
        return False
    try:
        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord

        with session_scope(engine) as db:
            row = db.get(ChatThreadRecord, sid)
            raw_msgs = getattr(row, "messages_json", "") if row is not None else ""
            raw_setup = getattr(row, "setup_json", "") if row is not None else ""
        setup = json.loads(raw_setup or "{}")
        if isinstance(setup, dict) and setup.get("local_only") is True:
            return True
        msgs = json.loads(raw_msgs or "[]")
        for m in msgs if isinstance(msgs, list) else []:
            if isinstance(m, dict) and m.get("role") == "user" and m.get("turnId") == turn_id:
                return m.get("localOnly") is True
    except Exception:  # noqa: BLE001 — unread: the caller's own knowledge decides
        log.debug("could not read coding session %s for Local only", sid, exc_info=True)
    return False


def coding_reply_hook(
    platform: Any, thread_id: str, session_id: str, name: str, turn_id: str, log_of: Any, *,
    local_only: bool = False,
) -> Any:
    """The end hook (``durable_turns.after_turn``) that writes a coding
    session's first reply home into the chat that started it. ``log_of`` is
    the turn's ``TurnLog`` (its frames are read when the turn has ended).
    ``local_only``: the session was made Local only when the turn started.

    Local only stays local: a reply that ran Local only
    (:func:`turn_ran_local_only`, or ``local_only``) reports into a chat that
    is not Local only AT REPORT TIME (the chat's switch may have been turned
    off while it ran) without its words or files (:func:`coding_report`'s
    ``words_home``). Runs on a worker thread; never raises."""

    def _hook(status: str, _looked: bool) -> None:
        try:
            from ..agents.chat_delivery import report_to_chat
            from ..providers.egress import thread_local_only

            engine = getattr(platform, "engine", None)
            ran_local = bool(local_only) or turn_ran_local_only(engine, session_id, turn_id)
            words_home = ran_local and not thread_local_only(engine, thread_id)
            frames = getattr(log_of, "frames", None)
            report = coding_report(session_id, name, turn_id, status, frames, words_home=words_home)
            out = report_to_chat(platform, thread_id, report)
            if not out.get("ok"):
                log.warning("coding session %s could not report to chat %s: %s",
                            session_id, thread_id, out.get("why"))
        except Exception:  # noqa: BLE001 — a report never breaks a turn
            log.exception("coding session %s's reply could not come home", session_id)

    return _hook


__all__ = [
    "CARD_WORDS",
    "LIVE_RUN_KEY",
    "LOCAL_ONLY_WORDS",
    "NO_CHAT_WORDS",
    "START_CODING",
    "START_KINDS",
    "START_OBJECTIVE",
    "card_from_turn",
    "card_line",
    "coding_reply_hook",
    "coding_report",
    "live_run_of",
    "offer_start",
    "turn_ran_local_only",
    "write_card",
]
