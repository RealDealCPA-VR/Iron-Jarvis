"""Problem reports, the rest of the plan: plain chat and coding-session
failures can make a card too, and Local only still stays home.

Those calls have no run row to read a Local only flag from. Each call's OWN
event (``tool.executed`` / ``tool.denied``, ``payload.invocation_id``) is
stamped ``local_only`` by the event bus whenever Local only was on as it was
published. A call is read only when:

* its event was kept and carries no ``local_only`` key at all (any value,
  even ``false``, counts as on: fail closed);
* for a coding session (``build:<chat id>``), its chat still exists, the list
  of Local only chats can be read, and that chat is not on it.

No event (the history was tidied), a missing chat, or an unreadable list is
never read.
"""

from __future__ import annotations

import json

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.ids import new_id
from iron_jarvis.core.models import ChatThreadRecord, EventRecord, ToolInvocation
from iron_jarvis.improve import problem_cards as C

from tests.test_problem_reports_p2c import FAULT, NOW, _cards, desk  # noqa: F401 - the fixture

from datetime import timedelta


def _calls(desk, sid: str, n: int = 3, *, event: dict | None | str = "plain",
           etype: str = EventType.TOOL_EXECUTED) -> None:
    """``n`` failed read_document calls of session ``sid``, each with its own
    event: "plain" (no stamp), a dict (that payload, plus the id), or None
    (no event kept)."""
    with session_scope(desk.engine) as db:
        for i in range(n):
            row = ToolInvocation(session_id=sid, agent_run_id=sid, tool="read_document", ok=False, output=FAULT,
                                 args_json="{}", created_at=NOW - timedelta(minutes=i))
            db.add(row)
            if event is not None:
                payload = {"tool": "read_document", "invocation_id": row.id}
                if isinstance(event, dict):
                    payload.update(event)
                db.add(EventRecord(id=new_id("evt"), type=etype, session_id=sid,
                                   payload_json=json.dumps(payload), created_at=row.created_at))
        db.commit()


def _thread(desk, *, local_only: bool = False) -> str:
    tid = new_id("chat")
    with session_scope(desk.engine) as db:
        db.add(ChatThreadRecord(id=tid, title="t", setup_json=json.dumps({"local_only": True}) if local_only else ""))
        db.commit()
    return tid


# ---- plain chat --------------------------------------------------------------
def test_a_plain_chat_fault_with_its_unstamped_events_makes_a_card(desk):
    _calls(desk, C.CHAT_SESSION)
    (fp,) = C.refresh(desk.engine, now=NOW)
    assert C.get(desk.engine, fp).tool == "read_document"


@pytest.mark.parametrize("event", [{"local_only": True}, {"local_only": False}, {"local_only": "odd"}, None])
def test_a_plain_chat_call_stamped_local_only_or_with_no_event_is_never_read(desk, event):
    _calls(desk, C.CHAT_SESSION, 5, event=event)
    assert C.refresh(desk.engine, now=NOW) == [] and _cards(desk) == []


def test_a_refused_plain_chat_call_is_still_no_failure(desk):
    _calls(desk, C.CHAT_SESSION, 5, etype=EventType.TOOL_DENIED)
    assert C.refresh(desk.engine, now=NOW) == []


# ---- coding sessions ---------------------------------------------------------
def test_a_coding_session_fault_makes_a_card_and_an_attempt_counts_as_its_session(desk):
    tid = _thread(desk)
    _calls(desk, f"build:{tid}", 2)
    _calls(desk, f"build:{tid}~try2", 1)
    (fp,) = C.refresh(desk.engine, now=NOW)
    assert C.get(desk.engine, fp).count == 3


@pytest.mark.parametrize("case", ["local_only_chat", "missing_chat", "stamped", "no_event", "list_unreadable"])
def test_a_coding_session_call_that_may_be_local_only_is_never_read(desk, monkeypatch, case):
    if case == "local_only_chat":
        _calls(desk, f"build:{_thread(desk, local_only=True)}", 5)
    elif case == "missing_chat":
        _calls(desk, "build:chat_000000000000", 5)
    elif case == "stamped":
        _calls(desk, f"build:{_thread(desk)}", 5, event={"local_only": True})
    elif case == "no_event":
        _calls(desk, f"build:{_thread(desk)}", 5, event=None)
    elif case == "list_unreadable":
        monkeypatch.setattr(C, "_local_threads", lambda engine: None)
        _calls(desk, f"build:{_thread(desk)}", 5)
    assert C.refresh(desk.engine, now=NOW) == [] and _cards(desk) == []


# ---- the rule itself ---------------------------------------------------------
def test_the_rule_reads_only_what_is_plainly_not_local_only():
    s = {"a": False, "b": True}
    assert C.home_ok("chat", "a", s, set(), None) is True
    assert C.home_ok("chat", "b", s, set(), None) is False
    assert C.home_ok("chat", "missing", s, set(), None) is False
    assert C.home_ok("build:t1", "a", s, {"t1"}, frozenset()) is True
    assert C.home_ok("build:t1~try3", "a", s, {"t1"}, frozenset()) is True
    assert C.home_ok("build:t1", "a", s, {"t1"}, frozenset({"t1"})) is False
    assert C.home_ok("build:t1", "a", s, {"t1"}, None) is False
    assert C.home_ok("build:t1", "a", s, set(), frozenset()) is False
    assert C.home_ok("session_x", "a", s, {"t1"}, frozenset()) is False
