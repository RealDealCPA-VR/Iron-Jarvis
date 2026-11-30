"""Idea 39, phase 39-b: a note sent to a run while it works.

``POST /sessions/{id}/note`` keeps the note on the run (``agents/run_notes``,
one ``RunNote`` row each); the agent loop reads the unread notes at the top of
its NEXT step as the user's own words and marks them read in the same write,
so each note is read exactly once. A note to a run that ended, to no run, an
empty or too-long note are refused in words. Through the real app and
runtime; only the model is scripted.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents import run_notes as RN
from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]


class _Worker(MockLLMAdapter):
    """Step 1 waits on ``gate`` (a note can arrive meanwhile), then lists its
    folder; step 2 lists it again; step 3 answers. Every call's messages are
    recorded."""

    gate = threading.Event()
    started = threading.Event()
    calls: list[list[tuple[str, str]]] = []

    async def complete(self, *, system, messages, tools, **kw):
        _Worker.calls.append([(m.role, str(m.content or "")) for m in messages])
        n = len(_Worker.calls)
        if n == 1:
            _Worker.started.set()
            await asyncio.to_thread(_Worker.gate.wait, 30)
        if n <= 2:
            return LLMResponse(tool_calls=[ToolCall(id=f"l{n}", name="list_files", arguments={})],
                               finish_reason="tool_use")
        return LLMResponse(text="Listed the folder twice.", finish_reason="stop")


@pytest.fixture()
def app(tmp_path):
    _Worker.gate = threading.Event()
    _Worker.started = threading.Event()
    _Worker.calls = []
    a = create_app(str(tmp_path / "home"))
    a.state.platform.providers.register("mock", lambda model=None: _Worker())
    yield a
    _Worker.gate.set()


def _terminal(c: TestClient, sid: str) -> dict:
    end = time.monotonic() + 30
    while time.monotonic() < end:
        row = c.get(f"/sessions/{sid}").json()["session"]
        if row["status"] in ("completed", "failed", "cancelled"):
            return row
        time.sleep(0.05)
    raise AssertionError(f"run {sid} never ended")


def test_a_note_sent_mid_run_is_read_at_the_next_step_once_and_recorded(app):
    """MUTATION (red): drop the ``take_unread`` read from the runtime's step
    loop -> the note never reaches the model; mark nothing read in
    ``take_unread`` -> the note is read at every later step."""
    with TestClient(app) as c:
        r = c.post("/sessions", json={"task": "list the folder twice", "wait": False})
        assert r.status_code == 200, r.text
        sid = r.json()["id"]
        assert _Worker.started.wait(30), "the run never started"
        for text in ("Look in the reports folder first.", "And skip anything older than May."):
            sent = c.post(f"/sessions/{sid}/note", json={"text": text})
            assert sent.status_code == 200, sent.text
        _Worker.gate.set()
        done = _terminal(c, sid)
        assert done["status"] == "completed", done
        listed = c.get(f"/sessions/{sid}/notes").json()
        notes = listed["notes"]
    # Every note was read: the ended run leaves nothing unread to say.
    assert listed["left_unread"] == 0 and listed["left_unread_words"] == ""
    first, second, third = _Worker.calls
    expected = ("user", f"{RN.READ_HEADER}\n\nLook in the reports folder first.\n\nAnd skip anything older than May.")
    assert expected not in first
    # Read at the NEXT step, both notes in the order sent, as ONE user message.
    assert second[-1] == expected, second[-3:]
    # ...and exactly once: the step after carries it in its history, never again.
    assert sum(1 for m in third if m == expected) == 1
    assert [n["text"] for n in notes] == ["Look in the reports folder first.", "And skip anything older than May."]
    assert all(n["read_at"] for n in notes)


def test_notes_are_refused_in_words(app):
    """An ended run, no run, an empty note, a note too long, a full run."""
    _Worker.gate.set()
    with TestClient(app) as c:
        sid = c.post("/sessions", json={"task": "list the folder twice", "wait": False}).json()["id"]
        _terminal(c, sid)
        r = c.post(f"/sessions/{sid}/note", json={"text": "too late"})
        assert r.status_code == 409 and r.json()["detail"] == RN.ENDED_WORDS
        r = c.post("/sessions/no-such-run/note", json={"text": "hello"})
        assert r.status_code == 404 and r.json()["detail"] == RN.GONE_WORDS
        r = c.post(f"/sessions/{sid}/note", json={"text": "   "})
        assert r.status_code == 400 and r.json()["detail"] == RN.EMPTY_WORDS
        r = c.post(f"/sessions/{sid}/note", json={"text": "x" * (RN.MAX_NOTE_CHARS + 1)})
        assert r.status_code == 413 and r.json()["detail"] == RN.LONG_WORDS
        assert c.get(f"/sessions/{sid}/notes").json()["notes"] == []


def test_a_queued_run_takes_notes_and_a_full_one_refuses(app):
    """A run the governor parked has not read anything yet: its notes wait
    for its first step. At most ``MAX_NOTES_PER_RUN`` a run."""
    from iron_jarvis.core.models import Session, SessionStatus

    engine = app.state.platform.engine
    with session_scope(engine) as db:
        row = Session(task="queued work", status=SessionStatus.QUEUED)
        db.add(row)
        db.commit()
        db.refresh(row)
        sid = row.id
    for i in range(RN.MAX_NOTES_PER_RUN):
        RN.add_note(engine, sid, f"note {i}")
    with pytest.raises(RN.NoteRefused) as exc:
        RN.add_note(engine, sid, "one too many")
    assert str(exc.value) == RN.FULL_WORDS and exc.value.status == 409
    taken = RN.take_unread(engine, sid)
    assert taken == [f"note {i}" for i in range(RN.MAX_NOTES_PER_RUN)]
    assert RN.take_unread(engine, sid) == [], "a note is read exactly once"
    assert RN.read_message([]) == "" and RN.read_message(["  "]) == ""
    assert RN.take_unread(None, sid) == [] and RN.take_unread(engine, "") == []


class _LastStep(MockLLMAdapter):
    """Step 1 lists the folder; step 2 is the LAST (it answers), and waits on
    ``gate`` first, so a note can arrive while the run writes its answer."""

    gate = threading.Event()
    last = threading.Event()
    calls = 0

    async def complete(self, *, system, messages, tools, **kw):
        _LastStep.calls += 1
        if _LastStep.calls == 1:
            return LLMResponse(tool_calls=[ToolCall(id="l1", name="list_files", arguments={})],
                               finish_reason="tool_use")
        _LastStep.last.set()
        await asyncio.to_thread(_LastStep.gate.wait, 30)
        return LLMResponse(text="Listed the folder.", finish_reason="stop")


def test_a_note_sent_during_the_last_step_is_said_to_be_unread_once_the_run_ends(tmp_path):
    """39-b review: a note is read only at the top of a step, so one sent
    while the run writes its final answer is never read. The run's notes say
    so once it ends (``left_unread`` and its words), so the card does not
    leave "Note sent" as the last word; while the run goes, nothing is said.

    MUTATION (red): make ``left_unread`` return 0 -> the ended run claims
    nothing was left; drop its ``_GOING`` check -> a going run's card is told
    its note was not read."""
    _LastStep.gate = threading.Event()
    _LastStep.last = threading.Event()
    _LastStep.calls = 0
    a = create_app(str(tmp_path / "home"))
    a.state.platform.providers.register("mock", lambda model=None: _LastStep())
    try:
        with TestClient(a) as c:
            sid = c.post("/sessions", json={"task": "list the folder", "wait": False}).json()["id"]
            assert _LastStep.last.wait(30), "the run never reached its last step"
            sent = c.post(f"/sessions/{sid}/note", json={"text": "Also count the files."})
            assert sent.status_code == 200, sent.text
            going = c.get(f"/sessions/{sid}/notes").json()
            assert going["left_unread"] == 0 and going["left_unread_words"] == ""
            _LastStep.gate.set()
            done = _terminal(c, sid)
            assert done["status"] == "completed", done
            ended = c.get(f"/sessions/{sid}/notes").json()
    finally:
        _LastStep.gate.set()
    assert [n["read_at"] for n in ended["notes"]] == [None]
    assert ended["left_unread"] == 1 and ended["left_unread_words"] == RN.UNREAD_WORDS
    assert RN.left_unread(None, sid) == 0 and RN.left_unread(a.state.platform.engine, "nope") == 0
