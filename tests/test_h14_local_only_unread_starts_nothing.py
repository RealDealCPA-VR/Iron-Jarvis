"""H-14 (closing the kind H-12 found): a door that starts work FROM a chat
never starts it as an ordinary chat's when whether that chat is Local only
cannot be read.

``egress.thread_local_only`` answers "not Local only" when its read fails.
Five doors used it to decide whether work from a chat may reach a model off
this network:

* "Start it here" under a chat reply (``POST /missions`` with the chat): a
  Local only chat starts nothing; an unreadable one used to start the run on
  the default model. Now it starts nothing and says why (503,
  ``egress.LOCAL_ONLY_UNREAD_START_WORDS``).
* "Start a coding session here" (``POST /build/sessions`` with the chat): a
  Local only chat's session is Local only; an unreadable one used to start an
  ordinary session with the chat's words. Now nothing starts, in words.
* A goal made from a chat's card (``POST /goals`` with the chat): a Local
  only chat's goal is Local only and its understanding step stays on this
  network; an unreadable one used to make an ordinary goal and send its words
  to the default model. Now nothing is made and no model is asked.
* A schedule's fire and a rule's start reporting to a chat
  (``platform._schedule_report_options``, ``reflex/router.rule_report_options``):
  the chat's switch read at fire time; an unreadable one used to fire an
  ordinary run. Now the run is Local only.

The read fails inside the real reader: the chat's saved setup cannot be
parsed (H-12's own unreadable case), so the old reader answers "not Local
only" for the very same chat. Through the real daemon (``create_app``) and
its real routes; the models are the tests' own doubles.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers import egress
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.tools.base import ToolContext
from tests.test_leap39b_coding_here import _body as _coding_body
from tests.test_leap39b_coding_here import _sessions as _coding_sessions
from tests.test_leap39b_coding_here import work  # noqa: F401 — the shared fixture
from tests.test_build_sessions_v1367 import Script, asgi, wire
from tests.test_leap39b_start_here import LONG, _missions, team_app  # noqa: F401 — the shared fixture

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

#: A saved setup that cannot be parsed: the switch cannot be read.
UNREADABLE = "{not json"
WORDS = egress.LOCAL_ONLY_UNREAD_START_WORDS


def _chat(app_or_platform, setup: str = UNREADABLE) -> str:
    p = getattr(getattr(app_or_platform, "state", None), "platform", None) or app_or_platform
    rec = ChatThreadRecord(title="Launch plan", messages_json="[]", setup_json=setup)
    with session_scope(p.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        tid = rec.id
    assert egress.thread_local_only(p.engine, tid) is False or setup != UNREADABLE
    return tid


def _unreadable(p, tid: str) -> None:
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.setup_json = UNREADABLE
        db.add(row)
        db.commit()
    # The old reader says "not Local only"; the fail-closed one cannot tell.
    assert egress.thread_local_only(p.engine, tid) is False
    assert egress.thread_local_only_read(p.engine, tid) is None


def test_the_words_are_in_the_canon():
    from pathlib import Path

    vocab = (Path(__file__).resolve().parents[1] / "VOCABULARY.md").read_text(encoding="utf-8")
    assert WORDS in vocab


# --------------------------------------------------------------------------- #
# Start it here
# --------------------------------------------------------------------------- #


def test_start_it_here_starts_nothing_when_the_chats_switch_cannot_be_read(team_app):  # noqa: F811
    chat = _chat(team_app)
    with TestClient(team_app) as c:
        r = c.post("/missions", json={"objective": LONG, "chat_thread_id": chat, "request_turn": "t-h14"})
        assert r.status_code == 503 and r.json()["detail"] == WORDS, r.text
    assert _missions(team_app) == [], "a run was started from a chat whose Local only could not be read"


# --------------------------------------------------------------------------- #
# Start a coding session here
# --------------------------------------------------------------------------- #


async def test_a_coding_session_is_not_started_when_the_chats_switch_cannot_be_read(tmp_path, work):  # noqa: F811
    app = create_app(str(tmp_path / "home"))
    chat = _chat(app)
    script = wire(app, Script(["Built it."]))
    status, out = await asgi(app, "POST", "/build/sessions", _coding_body(work, chat))
    assert status == 503 and out["detail"] == WORDS, out
    assert _coding_sessions(app) == [], "a coding session was made"
    assert not script.calls, "a model was asked"


# --------------------------------------------------------------------------- #
# A goal from a chat's card
# --------------------------------------------------------------------------- #


def test_a_goal_from_a_chat_whose_switch_cannot_be_read_is_not_made_and_no_model_is_asked(tmp_path, monkeypatch):
    from iron_jarvis.capability_search import task_step
    from iron_jarvis.goals.models import GoalContractRecord

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    asked: list = []

    async def understand(*a, **kw):
        asked.append(a)
        return None, None

    monkeypatch.setattr(task_step, "understand", understand)
    chat = _chat(app)
    client = TestClient(app)
    try:
        r = client.post("/goals", json={
            "contract_text": "Get every supplier quote in.", "budget": {"max_dollars": 1}, "chat_thread_id": chat,
        })
        assert r.status_code == 503 and r.json()["detail"] == WORDS, r.text
        assert asked == [], "the goal's words went to a model"
        with session_scope(p.engine) as db:
            assert list(db.exec(select(GoalContractRecord))) == []
        # The control: the same chat read again (ordinary) makes the goal.
        with session_scope(p.engine) as db:
            row = db.get(ChatThreadRecord, chat)
            row.setup_json = "{}"
            db.add(row)
            db.commit()
        r = client.post("/goals", json={
            "contract_text": "Get every supplier quote in.", "budget": {"max_dollars": 1}, "chat_thread_id": chat,
        })
        assert r.status_code == 200, r.text
        assert r.json()["goal"].get("local_only") is not True
    finally:
        p.scheduler.shutdown()


# --------------------------------------------------------------------------- #
# A schedule's fire and a rule's start
# --------------------------------------------------------------------------- #


@pytest.fixture()
def desk(tmp_path):
    c = TestClient(create_app(str(tmp_path / "home")))
    p = c.app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    yield c, p
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _spy(monkeypatch, orch) -> list[dict]:
    seen: list[dict] = []
    real = orch.create_session

    async def spy(task, *a, **kw):
        seen.append(dict(kw.get("options") or {}))
        return await real(task, *a, **kw)

    monkeypatch.setattr(orch, "create_session", spy)
    return seen


def test_a_schedules_fire_is_local_only_when_its_chats_switch_cannot_be_read(desk, tmp_path, monkeypatch):
    from iron_jarvis.scheduling.tools import ScheduleCreateTool

    c, p = desk
    chat = _chat(p, "{}")
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine, thread_id=chat)
    r = asyncio.run(ScheduleCreateTool(p).execute(
        {"name": "Prices", "cron": "0 9 * * 5", "task": "check the prices"}, ctx))
    assert r.ok, r.error
    seen = _spy(monkeypatch, p.orchestrator)
    # The control: an ordinary chat fires an ordinary run.
    c.post("/schedules/Prices/run")
    assert seen and seen[-1].get("chat_thread_id") == chat and seen[-1].get("local_only") is not True, seen
    _unreadable(p, chat)
    c.post("/schedules/Prices/run")
    assert len(seen) == 2, seen
    assert seen[-1].get("local_only") is True, "the fire ran as an ordinary chat's while its switch was unread"


def test_a_rules_start_is_local_only_when_its_chats_switch_cannot_be_read(desk, tmp_path):
    from iron_jarvis.triggers import starts

    c, p = desk
    router = c.app.state.reflex_router
    router._launch = lambda coro, _sid: coro.close()
    chat = _chat(p, "{}")
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine, thread_id=chat)
    made = asyncio.run(p.registry.invoke(
        "reflex_create", {"rehearse_first": False, "name": "Orders", "source": "webhook", "match": "orders",
                          "action": "session", "task_template": "file the order"},
        ctx, p.permissions, session_allow=["reflex_create"]))
    assert made.ok, made.error

    def started() -> dict:
        out = asyncio.run(starts.hub_for(router).signal("webhook", fields={"slug": "orders", "body": ""}))
        sid = next(o.get("session_id") for o in out if o.get("session_id"))
        with session_scope(p.engine) as db:
            return session_options(db.get(Session, sid))

    # The control: an ordinary chat's rule starts an ordinary run.
    first = started()
    assert first.get("chat_thread_id") == chat and first.get("local_only") is not True, first
    _unreadable(p, chat)
    assert started().get("local_only") is True, "the rule ran as an ordinary chat's while its switch was unread"
