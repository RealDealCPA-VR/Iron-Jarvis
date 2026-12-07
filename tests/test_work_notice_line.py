"""03-b (build-out plan R3.35, idea 03): A SUGGESTION RIDES UNDER ONE REPLY IN
THE CHAT FOR ITS FOLDER.

A waiting suggestion from the owner's own record (03-a) whose folder is
EXACTLY this chat's folder rides as one quiet line under ONE reply
(``work_notice`` {id, title, facts, kind, how}), in BOTH chat lanes (the key
always present, null when there is nothing to say), and then never again.
Never in a folder above or below it, never beside a preference suggestion, a
client question or the morning line (the morning line first: the suggestion
keeps waiting for the next reply), never on the phone, the sidebar, a pane, a
coding session or Chat beside. A suggestion that is no longer true is
withdrawn before it is shown, but THIS chat is never "work resumed in its
folder". One client's work never reaches another client's chat (the turn's
wall), and a Local only one rides only a turn that itself stays on this
network. A Yes on a run kind passes the chat, so the run's last line comes
home there; Emergency stop still refuses it.

Through the real app factory, the real suggestion pass, the real chat lanes;
the model is a scripted stand-in (no tools), and nothing reaches a model.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

import iron_jarvis.daemon.chat_turn as CT
import iron_jarvis.daemon.routes.chat as chat_routes
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import AgentRun, ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.motivation import notices as N
from iron_jarvis.motivation.models import ProposalRecord
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.failure_words import phone_surface, reset_surface, set_sidebar_surface
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.workmap.index import work_map
from tests.test_work_notices import _chat, _open_item

LANES = ("post", "stream")


@pytest.fixture(autouse=True)
def _a_line_never_misses_its_wait_on_a_busy_runner():
    """(H-9) The lanes give the suggestion line's claim WORK_NOTICE_WAIT_S of wall clock (1 s) before the
    reply goes out without it. A loaded CI runner can take longer than that,
    so a test that waits for the suggestion line would see None and pass only on its retry
    (the repeat line's did: v1.690.1). Every test here gets a wait no runner
    reaches; the wait itself is pinned by test_a_suggestion_line_past_the_lanes_wait_takes_nothing, which sets its own. Its
    own MonkeyPatch, so a test's ``monkeypatch.undo()`` keeps it."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(CT, "WORK_NOTICE_WAIT_S", 60.0)
        yield


def _scripted(platform, monkeypatch, final: str = "Done.") -> None:
    """The chat model: one answer, no tools (both lanes)."""

    async def fake_complete(*, system, messages, tools=None, **kw):
        return RouteResult(LLMResponse(text=final, usage={"input_tokens": 3, "output_tokens": 1}), "mock", "mock")

    async def fake_stream(*, system, messages, tools=None, **kw):
        yield {"type": "text", "text": final}
        yield {"type": "final", "response": LLMResponse(text=final, usage={"input_tokens": 3, "output_tokens": 1}),
               "provider": "mock", "model": "mock"}

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.router, "stream", fake_stream)


def _failed_run(s, folder: str, *, days_ago: float = 3.0) -> str:
    """Work that failed in ``folder`` and was never picked up (03-a's
    ``stalled_work``)."""
    when = utcnow() - timedelta(days=days_ago)
    with session_scope(s.engine) as db:
        row = Session(task="Tidy the intake folder", summary="It stopped on a missing file.",
                      status=SessionStatus.FAILED, origin="chat", workspace_path=folder, created_at=when,
                      finished_at=when, options_json="{}")
        db.add(row)
        db.commit()
        db.refresh(row)
        db.add(AgentRun(session_id=row.id))
        db.commit()
        sid = row.id
    s.wm.refresh(force=True)
    return sid


@pytest.fixture
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    _scripted(p, monkeypatch)
    s = SimpleNamespace(app=app, d=app.state.d, platform=p, engine=p.engine, home=p.config.home,
                        client=TestClient(app), tmp=tmp_path)
    s.wm = work_map(s.engine, s.home)
    s.intake = str(tmp_path / "Work" / "Intake")
    for f in (s.intake, str(Path(s.intake) / "Scans"), str(tmp_path / "Work" / "Other")):
        Path(f).mkdir(parents=True, exist_ok=True)
    s.hartleys = str(tmp_path / "Clients" / "Hartleys")
    s.smith = str(tmp_path / "Clients" / "Smith")
    _failed_run(s, s.intake)
    out = N.pass_once(p)
    assert out["made"] == 1, out
    (s.row,) = _rows(s)
    assert s.row.folder == s.intake and s.row.kind == N.KIND_STALLED
    return s


def _rows(s, **where) -> list[ProposalRecord]:
    with session_scope(s.engine) as db:
        q = select(ProposalRecord).where(ProposalRecord.source == "notice")
        for k, v in where.items():
            q = q.where(getattr(ProposalRecord, k) == v)
        return list(db.exec(q.order_by(ProposalRecord.created_at)))


def _row(s, pid: str) -> ProposalRecord:
    with session_scope(s.engine) as db:
        row = db.get(ProposalRecord, pid)
        db.expunge(row)
        return row


def _unshow(s, pid: str) -> None:
    with session_scope(s.engine) as db:
        row = db.get(ProposalRecord, pid)
        row.shown_at = None
        row.shown_in = None
        db.add(row)
        db.commit()


def _frames(raw: str) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        ev, data = None, ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if ev:
            out.append((ev, json.loads(data or "{}")))
    return out


def _turn(client, lane: str, text: str = "hello", **extra) -> dict:
    """One dashboard turn on ``lane``: the POST answer, or the stream's done frame."""
    payload = {"messages": [{"role": "user", "content": text}], "auto_tools": False, **extra}
    if lane == "post":
        r = client.post("/chat", json=payload)
        assert r.status_code == 200, r.text
        return r.json()
    r = client.post("/chat/stream", json=payload)
    assert r.status_code == 200, r.text
    done = [d for e, d in _frames(r.text) if e == "done"]
    assert done, r.text[-800:]
    return done[-1]


def _line(s) -> dict:
    return N.line_of(_row(s, s.row.id))


# --------------------------------------------------------------------------- #
# 1. both lanes, once, exactly that folder
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("first", LANES)
def test_both_lanes_carry_the_same_line_once_in_its_folder(desk, first):
    other = "stream" if first == "post" else "post"
    got = _turn(desk.client, first, workspace_dir=desk.intake)
    line = got["work_notice"]
    assert line is not None, got.get("work_notice")
    assert line["id"] == desk.row.id and line["kind"] == N.KIND_STALLED and line["how"] == N.HOW_CHAT
    assert line["title"] == desk.row.title and "Tidy the intake folder" in line["title"]
    assert line["facts"] and all(set(f) == {"text", "link"} for f in line["facts"])
    assert _row(desk, desk.row.id).shown_at is not None
    # The SAME turn on the other lane carries the same line (the claim given
    # back first: both lanes call the one helper).
    _unshow(desk, desk.row.id)
    again = _turn(desk.client, other, workspace_dir=desk.intake)
    assert again["work_notice"] == line
    # Never twice: the next reply on either lane carries null (the key is
    # always there, like client_question).
    for lane in LANES:
        nxt = _turn(desk.client, lane, "and now?", workspace_dir=desk.intake)
        assert "work_notice" in nxt and nxt["work_notice"] is None, (lane, nxt.get("work_notice"))
    # Showing it is not an answer: it still waits on Improvements.
    assert _row(desk, desk.row.id).status == "pending"


def test_only_in_exactly_that_folder(desk):
    """Done when: a suggestion for folder X shows under exactly one reply in
    a chat in X and nowhere else: not the folder above, not one below, not
    another, not a chat with no folder."""
    elsewhere = [
        {"workspace_dir": str(Path(desk.intake).parent)},
        {"workspace_dir": str(Path(desk.intake) / "Scans")},
        {"workspace_dir": str(desk.tmp / "Work" / "Other")},
        {},
    ]
    for lane in LANES:
        for extra in elsewhere:
            got = _turn(desk.client, lane, **extra)
            assert "work_notice" in got and got["work_notice"] is None, (lane, extra)
    assert _row(desk, desk.row.id).shown_at is None
    # The same folder written another way (a trailing slash) is the folder.
    got = _turn(desk.client, "post", workspace_dir=desk.intake + "/")
    assert got["work_notice"] == _line(desk)


# --------------------------------------------------------------------------- #
# 2. one line under a reply: never beside another question or the morning line
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("other", ["suggestion", "client_question", "review_line"])
def test_never_two_lines_under_one_reply(desk, monkeypatch, lane, other):
    """A reply that already carries the preference suggestion, the client
    question or the morning line carries no suggestion line, and the
    suggestion is NOT used up: it rides the next reply. The morning line
    wins because it is about last night only."""
    from iron_jarvis.learning import preferences as prefs

    said = {
        "suggestion": {"id": "pref_000000000001", "text": "Answer in short lines.", "count": 2, "quotes": [],
                       "since": ""},
        "client_question": {"id": "client_000000000001", "name": "Hartleys", "folders": 1, "work": 2},
        "review_line": {"night": "2026-12-01", "made": 2, "href": "/improvements"},
    }[other]

    async def fake_suggest(*a, **kw):
        return said if other == "suggestion" else None

    async def fake_question(*a, **kw):
        return said if other == "client_question" else None

    async def fake_review(*a, **kw):
        return said if other == "review_line" else None

    monkeypatch.setattr(prefs, "suggest_for_turn", fake_suggest)
    monkeypatch.setattr(CT, "client_question_for", fake_question)
    monkeypatch.setattr(CT, "review_line_for", fake_review)
    got = _turn(desk.client, lane, workspace_dir=desk.intake)
    assert got[other] == said
    assert got["work_notice"] is None
    assert _row(desk, desk.row.id).shown_at is None
    monkeypatch.setattr(CT, "client_question_for", lambda *a, **kw: _none())
    monkeypatch.setattr(CT, "review_line_for", lambda *a, **kw: _none())
    monkeypatch.setattr(prefs, "suggest_for_turn", lambda *a, **kw: _none())
    assert _turn(desk.client, lane, workspace_dir=desk.intake)["work_notice"] == _line(desk)


async def _none():
    return None


# --------------------------------------------------------------------------- #
# 3. only the chat page's own turns use it up
# --------------------------------------------------------------------------- #
async def _stream_done(platform, body, **kw) -> dict:
    gen = await chat_routes.stream_chat_turn(platform, {}, body, **kw)
    raw = []
    async for chunk in gen:
        raw.append(chunk.decode() if isinstance(chunk, bytes) else str(chunk))
    done = [d for e, d in _frames("".join(raw)) if e == "done"]
    assert done, "".join(raw)[-600:]
    return done[-1]


def test_the_phone_the_sidebar_a_pane_a_coding_session_and_chat_beside_never_take_it(desk):
    p, personas = desk.platform, desk.d._PERSONAS
    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False, workspace_dir=desk.intake)
    with phone_surface():
        for ask in (False, True):
            out = asyncio.run(CT.run_chat_turn(p, personas, body, suggest_preferences=ask))
            assert "work_notice" in out and out["work_notice"] is None
    token = set_sidebar_surface()
    try:
        done = asyncio.run(_stream_done(p, body, suggest_preferences=True, arm_family=frozenset()))
    finally:
        reset_surface(token)
    assert "work_notice" in done and done["work_notice"] is None
    for lane in LANES:
        assert _turn(desk.client, lane, workspace_dir=desk.intake, pane_id="pane-1")["work_notice"] is None
        beside = {"title": "Rules", "path": "/rules", "text": "Rules page"}
        assert _turn(desk.client, lane, workspace_dir=desk.intake, page_context=beside)["work_notice"] is None
    from iron_jarvis.providers.failure_words import set_build_surface

    token = set_build_surface()
    try:
        done = asyncio.run(_stream_done(p, body, suggest_preferences=True))
    finally:
        reset_surface(token)
    assert done["work_notice"] is None
    # None of them used it up: the chat page's next reply still gets it.
    assert _row(desk, desk.row.id).shown_at is None
    assert _turn(desk.client, "stream", workspace_dir=desk.intake)["work_notice"] == _line(desk)


def test_each_gate_of_the_lanes_helper_holds_on_its_own(desk):
    from iron_jarvis.providers.failure_words import mark_answers_the_phone, reset_answers_the_phone

    p = desk.platform
    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)

    def run(b=body, **kw):
        kw.setdefault("folder", desk.intake)
        return asyncio.run(CT.work_notice_for(p, b, **kw))

    assert run(dashboard=False) is None
    assert run(dashboard=True, sidebar=True) is None
    assert run(dashboard=True, folder="") is None
    assert run(dashboard=True, taken=({"x": 1},)) is None
    pane = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False, pane_id="pane-1")
    assert run(pane, dashboard=True) is None
    beside = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False,
                      page_context={"title": "Rules", "path": "/rules", "text": "x"})
    assert run(beside, dashboard=True) is None
    token = mark_answers_the_phone(True)
    try:
        assert run(dashboard=True) is None
    finally:
        reset_answers_the_phone(token)
    from iron_jarvis.providers.failure_words import set_build_surface

    token = set_build_surface()
    try:
        assert run(dashboard=True) is None
    finally:
        reset_surface(token)
    assert _row(desk, desk.row.id).shown_at is None
    assert run(dashboard=True, taken=(None, None, None)) == _line(desk)


def test_a_suggestion_line_past_the_lanes_wait_takes_nothing(desk, monkeypatch):
    """(H-9) The lanes' wait (WORK_NOTICE_WAIT_S) is also the claim's
    deadline: a claim that runs past it shows no line and the suggestion
    keeps waiting for the next reply in its folder."""
    import time as _time

    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)

    def run():
        return asyncio.run(CT.work_notice_for(desk.platform, body, folder=desk.intake, dashboard=True))

    real = N.line_for_turn

    def late(*a, **kw):
        # the claim runs only once the lane's deadline has passed: decided by
        # the clock's value, never by how long a sleep happened to last
        deadline = kw.get("deadline")
        while deadline is not None and _time.monotonic() <= deadline:
            _time.sleep(0.01)
        return real(*a, **kw)

    monkeypatch.setattr(N, "line_for_turn", late)
    monkeypatch.setattr(CT, "WORK_NOTICE_WAIT_S", 0.05)
    # asyncio.run waits for the worker thread, so the late claim has run here
    assert run() is None and _row(desk, desk.row.id).shown_at is None
    monkeypatch.setattr(N, "line_for_turn", real)
    monkeypatch.setattr(CT, "WORK_NOTICE_WAIT_S", 60.0)
    assert run() == _line(desk) and _row(desk, desk.row.id).shown_at is not None


# --------------------------------------------------------------------------- #
# 4. only what is still true, and never past its switches or Emergency stop
# --------------------------------------------------------------------------- #
def test_a_suggestion_no_longer_true_is_withdrawn_before_it_is_shown(desk):
    # The failed work was picked up again: newer work in that folder.
    _failed_run(desk, desk.intake, days_ago=0.01)
    with session_scope(desk.engine) as db:
        newer = db.exec(select(Session).where(Session.created_at > utcnow() - timedelta(hours=1))).first()
        newer.status = SessionStatus.COMPLETED
        db.add(newer)
        db.commit()
    desk.wm.refresh(force=True)
    got = _turn(desk.client, "post", workspace_dir=desk.intake)
    assert got["work_notice"] is None
    row = _row(desk, desk.row.id)
    assert row.status == "withdrawn" and row.shown_at is None


def test_this_chat_is_never_work_resumed_but_another_chat_is(desk):
    """Being in the chat for that folder is the moment the line is for: the
    chat itself (in the work record, newer than the suggestion) does not
    withdraw it. Another chat there since does (the work was picked up)."""
    here = _chat(desk, "Intake today", desk.intake, days_ago=0.0)
    assert _turn(desk.client, "post", workspace_dir=desk.intake, thread_id=here)["work_notice"] == _line(desk)
    _unshow(desk, desk.row.id)
    other = _chat(desk, "Intake again", desk.intake, days_ago=0.0)
    assert other != here
    got = _turn(desk.client, "stream", workspace_dir=desk.intake, thread_id=here)
    assert got["work_notice"] is None
    assert _row(desk, desk.row.id).status == "withdrawn"


@pytest.mark.parametrize("lane", LANES)
def test_the_chat_a_line_rode_in_never_withdraws_it_later_but_another_chat_does(desk, lane):
    """Review (03-b): the reply that carried the line makes its chat newer
    than the suggestion, so the NEXT suggestion pass (and the check before a
    phone message) read that chat as "work resumed" and withdrew every
    unanswered line within hours. The claim records the chat it rode in;
    only OTHER work in the folder since withdraws it."""
    here = _chat(desk, "Intake today", desk.intake, days_ago=0.0)
    assert _turn(desk.client, lane, workspace_dir=desk.intake, thread_id=here)["work_notice"] == _line(desk)
    assert _row(desk, desk.row.id).shown_in == here
    for _ in range(2):
        assert N.pass_once(desk.platform)["withdrawn"] == 0
        assert _row(desk, desk.row.id).status == "pending"
        assert N.still_true(desk.platform, desk.row.id) is True
    # The owner can still answer it on the line and on Improvements.
    assert any(p["id"] == desk.row.id for p in desk.client.get("/proposals?status=pending").json()["proposals"])
    # Another chat in that folder since: the work was picked up.
    _chat(desk, "Intake again", desk.intake, days_ago=0.0)
    assert N.pass_once(desk.platform)["withdrawn"] == 1
    assert _row(desk, desk.row.id).status == "withdrawn"


def test_a_new_chats_first_turn_keeps_its_line_once_the_page_names_the_chat(desk):
    """A new chat's first turn names no chat yet: the claim records the turn,
    and the chat the page linked it to (the turn's own record) is that line's
    chat from then on."""
    from iron_jarvis.core.models import ChatTurnRecord

    turn = "turn-03b-review-first"
    assert N.line_for_turn(desk.platform, folder=desk.intake, turn_id=turn) == _line(desk)
    assert _row(desk, desk.row.id).shown_in == f"turn:{turn}"
    here = _chat(desk, "New chat", desk.intake, days_ago=0.0)
    with session_scope(desk.engine) as db:
        db.add(ChatTurnRecord(id=turn, thread_id=here, status="done"))
        db.commit()
    assert N.pass_once(desk.platform)["withdrawn"] == 0
    assert _row(desk, desk.row.id).status == "pending"
    _chat(desk, "Another chat", desk.intake, days_ago=0.0)
    assert N.pass_once(desk.platform)["withdrawn"] == 1


@pytest.mark.parametrize("lane", LANES)
def test_both_lanes_record_a_new_chats_turn_with_its_line(desk, lane):
    """The lanes' helper hands the turn's name to the claim when the turn
    names no chat yet (both lanes, one helper)."""
    turn = f"turn-03b-review-{lane}"
    got = _turn(desk.client, lane, workspace_dir=desk.intake, turn_id=turn)
    assert got["work_notice"] == _line(desk)
    assert _row(desk, desk.row.id).shown_in == f"turn:{turn}"


def test_no_line_under_emergency_stop_or_with_its_switches_off(desk):
    for key, value in (("autonomy_kill_switch", True), ("notice_work", False), ("notice_stalled_work", False)):
        old = getattr(desk.platform.config, key)
        setattr(desk.platform.config, key, value)
        try:
            for lane in LANES:
                assert _turn(desk.client, lane, workspace_dir=desk.intake)["work_notice"] is None, key
        finally:
            setattr(desk.platform.config, key, old)
        assert _row(desk, desk.row.id).shown_at is None
    assert _turn(desk.client, "post", workspace_dir=desk.intake)["work_notice"] == _line(desk)


def test_the_claim_is_a_compare_and_set_and_a_late_one_is_given_back(desk, monkeypatch):
    import time

    # Past the lane's wait: nothing is claimed (the reply went out without it).
    assert N.line_for_turn(desk.platform, folder=desk.intake, deadline=time.monotonic() - 1) is None
    assert _row(desk, desk.row.id).shown_at is None
    # Another window claims it between this one's read and its write.
    real = N._still_true

    def racing(*a, **kw):
        got = real(*a, **kw)
        with session_scope(desk.engine) as db:
            row = db.get(ProposalRecord, desk.row.id)
            row.shown_at = utcnow()
            db.add(row)
            db.commit()
        return got

    monkeypatch.setattr(N, "_still_true", racing)
    assert N.line_for_turn(desk.platform, folder=desk.intake) is None


def test_a_claim_whose_write_lands_after_the_reply_left_is_given_back(desk, monkeypatch):
    """The write waited (a lock) past the lane's wait: the reply went out
    without the line, so the claim is rolled back and the next reply gets it."""
    ticks = iter([50.0, 150.0])  # before the write: in time; after it: past the deadline
    monkeypatch.setattr(N, "time", SimpleNamespace(monotonic=lambda: next(ticks, 150.0)))
    assert N.line_for_turn(desk.platform, folder=desk.intake, deadline=100.0) is None
    assert _row(desk, desk.row.id).shown_at is None
    monkeypatch.undo()
    assert N.line_for_turn(desk.platform, folder=desk.intake) == _line(desk)


# --------------------------------------------------------------------------- #
# 5. one client's work never reaches another client's chat; Local only stays
# --------------------------------------------------------------------------- #
def _smith_map(monkeypatch, desk):
    from iron_jarvis.workmap import keys
    from iron_jarvis.workmap.clients import ClientRoot, names, store

    key = keys.folder_key(keys.home_folder(desk.smith))
    cmap = store.ClientMap(
        version=1, confirmed=(ClientRoot("client_00000000000b", "Smith", key, desk.smith),), waiting=(),
        names={"client_00000000000b": ("Smith", names.signature("Smith"), ())}, waiting_names={},
    )
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)
    return cmap


def test_a_suggestion_that_names_another_client_stays_out_of_this_chat(desk, monkeypatch):
    site = str(desk.tmp / "Projects" / "Website")
    Path(site).mkdir(parents=True, exist_ok=True)
    tid = _chat(desk, "Site copy", site)
    _open_item(desk, tid, "Ask Smith for the bank letter")
    N.pass_once(desk.platform)
    (named,) = _rows(desk, kind=N.KIND_OPEN)
    assert "Smith" in named.title
    _smith_map(monkeypatch, desk)
    # The chat in that folder that does not name Smith is not told Smith's work.
    for lane in LANES:
        assert _turn(desk.client, lane, workspace_dir=site)["work_notice"] is None
    assert _row(desk, named.id).shown_at is None
    # The owner names Smith in this chat: the wall lets it through.
    got = _turn(desk.client, "post", "What does Smith still need?", workspace_dir=site)
    assert got["work_notice"] is not None and got["work_notice"]["id"] == named.id


def test_an_unreadable_client_map_shows_nothing(desk, monkeypatch):
    from iron_jarvis.workmap.clients import store

    def broken(engine):
        raise store.ClientsUnreadable("no")

    monkeypatch.setattr(store, "load_map", broken)
    with pytest.raises(store.ClientsUnreadable):
        N.line_for_turn(desk.platform, folder=desk.intake)
    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)
    assert asyncio.run(CT.work_notice_for(desk.platform, body, folder=desk.intake, dashboard=True)) is None
    for lane in LANES:
        assert _turn(desk.client, lane, workspace_dir=desk.intake)["work_notice"] is None
    assert _row(desk, desk.row.id).shown_at is None


def test_a_local_only_suggestion_rides_only_a_turn_that_stays_on_this_network(desk):
    from iron_jarvis.providers import egress

    with session_scope(desk.engine) as db:
        row = db.get(ProposalRecord, desk.row.id)
        row.local_only = True
        db.add(row)
        db.commit()
    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)
    assert asyncio.run(CT.work_notice_for(desk.platform, body, folder=desk.intake, dashboard=True)) is None
    with egress.local_only_scope(True, "anthropic"):  # sent off this network with the one-message OK
        assert asyncio.run(CT.work_notice_for(desk.platform, body, folder=desk.intake, dashboard=True)) is None
    assert _row(desk, desk.row.id).shown_at is None
    with egress.local_only_scope(True, ""):
        got = asyncio.run(CT.work_notice_for(desk.platform, body, folder=desk.intake, dashboard=True))
    assert got is not None and got["id"] == desk.row.id


# --------------------------------------------------------------------------- #
# 6. written home with the reply; a Yes from the line comes home
# --------------------------------------------------------------------------- #
def test_a_reply_written_home_keeps_its_line_and_nothing_else_under_the_key(desk):
    from iron_jarvis.daemon.chat_append import _clean_line
    from iron_jarvis.daemon.durable_turns import reply_line

    line = _line(desk)
    got = reply_line("turn-1", [("token", {"text": "Hi"}), ("done", {"reply": "Hi", "work_notice": line})], "done")
    assert got["workNotice"] == line
    kept = _clean_line({**got}, "2026-12-02T09:00:00+00:00")
    assert kept["workNotice"] == line
    answered = _clean_line({"role": "assistant", "content": "x", "workNotice": {**line, "state": "no", "note": "OK"}},
                           "2026-12-02T09:00:00+00:00")
    assert answered["workNotice"]["state"] == "no" and answered["workNotice"]["note"] == "OK"
    for junk in ({**line, "id": "../etc"}, {**line, "kind": "anything"}, {**line, "how": "shell"},
                 {**line, "title": ""}, "text"):
        out = _clean_line({"role": "assistant", "content": "x", "workNotice": junk}, "2026-12-02T09:00:00+00:00")
        assert "workNotice" not in out, junk
    outside = N.clean_line({**line, "facts": [{"text": "a", "link": "https://example.com"},
                                              {"text": "b", "link": "//x"}]})
    assert [f["link"] for f in outside["facts"]] == ["", ""]
    assert "workNotice" not in reply_line("turn-2", [("done", {"reply": "Hi", "work_notice": None})], "done")


class _Orch:
    """Records the run a Yes starts (no agent runs)."""

    def __init__(self):
        self.calls: list[dict] = []

    async def create_session(self, task, agent_type, **kw):
        self.calls.append({"task": task, **kw})
        return SimpleNamespace(id="session_000000000001", input_tokens=0, output_tokens=0)

    async def run_session(self, sid):
        return SimpleNamespace(id=sid, input_tokens=0, output_tokens=0)

    def register_running(self, *a):
        pass


def test_a_yes_on_a_run_from_the_line_brings_its_last_line_home_and_emergency_stop_refuses_it(desk, monkeypatch):
    from iron_jarvis.sentinels.models import SentinelRecord

    folder = str(desk.tmp / "Work" / "Inbox")
    Path(folder).mkdir(parents=True, exist_ok=True)
    with session_scope(desk.engine) as db:
        w = SentinelRecord(name="Inbox", kind="file", config_json=json.dumps({"path": folder}), enabled=True)
        db.add(w)
        db.commit()
        db.refresh(w)
        db.expunge(w)
    row = N.mint_watcher(desk.platform, w, [{"path": str(Path(folder) / "a.txt")}])
    assert row is not None and row.decoded_action()["how"] == N.HOW_RUN
    chat = _chat(desk, "Inbox", folder, days_ago=0.0)
    orch = _Orch()
    monkeypatch.setattr(desk.platform.intent, "orchestrator", orch)
    # Emergency stop: the line's Yes is refused like the page's.
    desk.platform.config.autonomy_kill_switch = True
    stopped = desk.client.post(f"/proposals/{row.id}/approve", json={"chat_thread_id": chat})
    assert stopped.status_code == 403 and orch.calls == []
    # In the app's word (the line and Improvements show this detail as it
    # stands): Emergency stop, never the engine's "kill switch" (03-b review).
    from iron_jarvis.motivation.engine import EMERGENCY_STOP_YES

    assert stopped.json()["detail"] == EMERGENCY_STOP_YES
    assert "Emergency stop" in EMERGENCY_STOP_YES and "kill switch" not in EMERGENCY_STOP_YES.lower()
    # The line's test drives the same words, and the line's "gone" sentence is
    # the phone's (one sentence for one thing).
    from iron_jarvis.motivation import notice_phone as NP

    root = Path(__file__).resolve().parents[1] / "dashboard"
    line_test = (root / "__tests__" / "work-notice-line.test.tsx").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert f'"{EMERGENCY_STOP_YES}"' in line_test
    line_lib = (root / "lib" / "workNotice.ts").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert f'WORK_NOTICE_GONE = "{NP.NOT_WAITING}"' in line_lib
    desk.platform.config.autonomy_kill_switch = False
    yes = desk.client.post(f"/proposals/{row.id}/approve", json={"chat_thread_id": chat})
    assert yes.status_code == 200, yes.text
    assert orch.calls[-1]["chat_thread_id"] == chat and orch.calls[-1]["workspace_root"] == folder
    # A chat that cannot take reports is dropped: the run reports nowhere.
    row2 = N.mint_watcher(desk.platform, w, [{"path": str(Path(folder) / "b.txt")}])
    assert row2 is not None and row2.id != row.id
    assert desk.client.post(f"/proposals/{row2.id}/approve", json={"chat_thread_id": "nope"}).status_code == 200
    assert "chat_thread_id" not in orch.calls[-1]
    # No body: exactly as before.
    with session_scope(desk.engine) as db:
        assert db.exec(select(ChatThreadRecord).where(ChatThreadRecord.id == chat)).first() is not None
