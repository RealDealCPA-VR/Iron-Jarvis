"""Intent-first release 2: the bug-icon report says what Iron Jarvis understood.

``docs/INTENT-FIRST-TOOLS-PLAN-2026-12-03.md``, findings 2 and 9: beside each
plain chat reply Iron Jarvis asks the reply's own model which of its features
the message needs ("Feature lookup first", ``capability_search/route``). When
a weak model's tool limit was full the answer had nowhere to go: the reply was
told nothing, the record kept nothing, and the copied report could not say
what Iron Jarvis understood.

Pinned here, through the REAL stream and POST lanes with a scripted model:

* the reply's usage row keeps what the step named, whether it answered in
  time, and what became of each pick (``AgentRun.understood_json``), feature
  names and codes only: never the user's words;
* the copied report prints it under "What Iron Jarvis took the request to
  need", and says which pick got no place and why (red before this release:
  the report had no such section);
* a pick that gets no place is told to the model in that same reply, in both
  lanes, in the system prompt before the history is planned;
* the record survives a restart, and a database older than the column gains
  it (the additive reconciler);
* a Local only chat still copies nothing.

Every request and file name here is made up.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from iron_jarvis.agents import fix_request_reply as FRR
from iron_jarvis.capability_search import join as J
from iron_jarvis.capability_search import route as RT
from iron_jarvis.capability_search import understood as U
from iron_jarvis.core.db import open_db, session_scope
from iron_jarvis.core.models import AgentRun, ChatThreadRecord
from iron_jarvis.envelope.profile import CapabilityProfile
from iron_jarvis.providers.adapters.base import LLMMessage
from tests.test_route_first_v1489 import Routing, Slow, _post, _stream
from tests.test_script_power_lanes_v1473 import _body, _call

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

NAME = J.NAME
#: A made-up word of the user's own: it must never reach the record.
OWN_WORD = "Zorblatt"
ASK = f"Could you put the {OWN_WORD} quarterly reports together as one file for me"
#: Three tools the user switched on themselves: a weak model's limit of three
#: is then full, and the lookup tool gets no place (finding 2).
EXPLICIT = ["read_document", "list_files", "image_info"]
THREAD = "chat_if2_understood"


#: The waits the reply gives the understanding step before it begins
#: (``route.head_start_s``): 1.5 s, or 4 s (6 at most) on a model of the
#: user's own, which "tiny" on Ollama is.
_HEAD_STARTS = ("HEAD_START_S", "OWN_MODEL_WAIT_S", "OWN_MODEL_WAIT_MAX_S")


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    """Both lookup settings on, a scripted model standing in for a real one
    (route-first's own desk: the demo model is never asked).

    H-20: the scripted step answers at once, but on a loaded runner its own
    preparation outlasted the reply's 4 s wait and the reply began without
    it (Release 48118656840: "The understanding step did not answer in
    time"). These tests pin what the record and the report say of an answer,
    not how fast a runner prepares one: every head start gets room only a
    broken run reaches, and the wait ends the moment the step is in. The
    tests of a late answer set their own (``_quick_head_start``)."""
    from iron_jarvis.daemon.app import create_app

    for name in _HEAD_STARTS:
        monkeypatch.setattr(RT, name, 60.0)
    app = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    cfg = app.state.platform.config
    cfg.capability_search = True
    cfg.capability_route = True
    cfg.default_provider = "claude-cli"
    J.FOUND.clear()
    yield app, ws
    J.FOUND.clear()


def _quick_head_start(monkeypatch) -> None:
    """A reply that begins before the step answers, whichever model it is."""
    for name in _HEAD_STARTS:
        monkeypatch.setattr(RT, name, 0.05)


def _slower_than_the_products_wait(monkeypatch) -> None:
    """A runner slower than every head start the product ships (6 s at most):
    the reply's wait for the step runs out before the step is in, as it did
    on Release 48118656840. Any longer wait waits for real."""
    from iron_jarvis.daemon import chat_turn

    real = chat_turn.RouteFirst.__init__

    async def busy(tasks, timeout=None):
        if timeout is not None and timeout <= 6.0:
            return set(), set(tasks)
        return await asyncio.wait(tasks, timeout=timeout)

    def init(self, task):
        real(self, task)
        self.waiter = busy

    monkeypatch.setattr(chat_turn.RouteFirst, "__init__", init)


def _weak(app, monkeypatch) -> None:
    """(ollama, tiny) is a measured weak model: three tools a reply."""
    providers = app.state.platform.providers
    real = providers.capability_profile
    weak = CapabilityProfile(
        model_id="tiny", provider="ollama", source="probed", probed_at="2026-08-22T00:00:00+00:00",
        tool_protocols={"native": 0.5, "strict_json": 0.6},
        measured_fields=["tool_protocols.native", "tool_protocols.strict_json"],
    )
    assert weak.max_tools() == 3

    def fake(provider: str, model: str):
        return weak if (provider, model) == ("ollama", "tiny") else real(provider, model)

    monkeypatch.setattr(providers, "capability_profile", fake)


def _weak_body(ws, text: str = ASK, **extra) -> dict:
    return _body(ws, text, provider="ollama", model="tiny", tools=list(EXPLICIT), thread_id=THREAD, **extra)


def _row(app, thread: str = THREAD) -> AgentRun:
    with session_scope(app.state.platform.engine) as db:
        from sqlmodel import select

        rows = list(db.exec(select(AgentRun).where(AgentRun.session_id == "chat", AgentRun.thread_id == thread)))
        for r in rows:
            db.expunge(r)
    (row,) = [r for r in rows if not r.result]
    return row


def _save_chat(engine, body: dict, *, start: datetime, end: datetime, setup: "dict | None" = None) -> None:
    """The chat as the page saves it: the question and the reply, both with
    the reply's id, the reply with its timing."""
    ms = lambda t: int(t.timestamp() * 1000)  # noqa: E731
    lines = [
        {"role": "user", "content": body["messages"][0]["content"], "turnId": body["turn_id"],
         "at": start.isoformat()},
        {"role": "assistant", "content": "I have no tool for that in this chat.", "turnId": body["turn_id"],
         "at": end.isoformat(), "timing": {"startedAt": ms(start), "endedAt": ms(end)},
         "route": {"provider": "ollama", "model": "tiny", "local_only": False}},
    ]
    with session_scope(engine) as db:
        rec = db.get(ChatThreadRecord, body["thread_id"])
        if rec is None:
            rec = ChatThreadRecord(id=body["thread_id"], title="Reports", owner="user")
        rec.messages_json = json.dumps(lines)
        rec.setup_json = json.dumps(setup or {})
        db.add(rec)
        db.commit()


def _section(text: str) -> str:
    """The report's new section, up to the next heading."""
    assert U.HEADING in text, text
    rest = text.split(U.HEADING, 1)[1]
    return rest.split("\n## ", 1)[0]


async def _weak_turn(app, ws, monkeypatch, *, lane: str = "stream", picks=None):
    _weak(app, monkeypatch)
    body = _weak_body(ws)
    model = Routing(["I have no tool for that in this chat."],
                    picks=picks if picks is not None else ["pdf_arrange", ASK])
    start = datetime.now(timezone.utc) - timedelta(seconds=5)
    if lane == "stream":
        await _stream(app, body, model)
    else:
        await _post(app, body, model)
    end = datetime.now(timezone.utc) + timedelta(seconds=5)
    return body, model, start, end


# =========================================================================== #
# the report (red before this release: it had no such section)
# =========================================================================== #
@pytest.mark.asyncio
async def test_the_copied_report_says_which_pick_got_no_place_and_why(desk, monkeypatch):
    app, ws = desk
    body, model, start, end = await _weak_turn(app, ws, monkeypatch)
    assert len(model.route_calls) == 1, "the understanding step ran"
    assert NAME not in model.offered[0] and "pdf_arrange" not in model.offered[0], model.offered[0]
    engine = app.state.platform.engine
    _save_chat(engine, body, start=start, end=end)
    out = FRR.build_report(engine, thread_id=THREAD, turn_id=body["turn_id"], version="1.0.0", os_name="Test OS")
    section = _section(out["text"])
    assert "before the reply began" in section, section
    assert "1. pdf_arrange (tool): no place: " + J.WHY_BUDGET + "." in section, section
    assert "It also gave 1 name that is not on Iron Jarvis's list of features" in section, section
    assert OWN_WORD not in section
    assert "src/iron_jarvis/capability_search/understood.py" in out["text"]


def test_every_state_reads_in_plain_words():
    rec = {"v": 1, "state": "answered", "used": "round", "secs": 3.2, "picks": [
        {"id": "pdf_arrange", "kind": "tool", "got": "asks"},
        {"id": "history_search", "kind": "tool", "got": "ready"},
        {"id": "default_model", "kind": "setting", "tool": "config_change", "got": "none", "why": "local"},
        {"id": "models-page", "kind": "page", "got": "said"},
    ]}
    text = "\n".join(U.report_lines(rec))
    assert "answered in 3.2 s, after the reply began: its picks joined at the end of a tool round" in text
    assert "1. pdf_arrange (tool): got a place: it asks first (an approval card" in text
    assert "2. history_search (tool): got a place, ready to use." in text
    assert "3. default_model (setting, through config_change): no place: " + J.WHY_LOCAL + "." in text
    assert "4. models-page (page): named to the model as it is" in text
    assert "did not run for this reply: Auto tools is off" in "\n".join(
        U.report_lines({"state": "off", "why": "auto_tools"}))
    assert "did not answer in time" in "\n".join(U.report_lines({"state": "slow"}))
    assert "it did not answer in time and was stopped" in "\n".join(
        U.report_lines({"state": "failed", "why": "timeout"}))
    assert "needs none of Iron Jarvis's features" in "\n".join(U.report_lines({"state": "empty"}))
    assert "only after the reply could use it" in "\n".join(U.report_lines(
        {"state": "late", "secs": 9.0, "picks": [{"id": "pdf_arrange", "kind": "tool", "got": "late"}]}))
    assert "Not recorded" in "\n".join(U.report_lines(None))
    # Every reason code the record can hold has its words.
    for code in J.WHY_CODES:
        assert J.WHY_CODES[code] in "\n".join(U.report_lines(
            {"state": "answered", "used": "first", "picks": [{"id": "x", "kind": "tool", "got": "none", "why": code}]}))


# =========================================================================== #
# the model is told, in both lanes, before the history is planned
# =========================================================================== #
@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_the_model_is_told_about_a_pick_with_no_place(desk, monkeypatch, lane):
    app, ws = desk
    _body_, model, _s, _e = await _weak_turn(app, ws, monkeypatch, lane=lane)
    first = model.systems[0]
    assert "`pdf_arrange` did not join: " + J.WHY_BUDGET + "." in first, first
    assert RT.NO_PLACE_LEAD.strip() in first and RT.NO_PLACE_TAIL.strip() in first
    assert OWN_WORD not in first.split(RT.NO_PLACE_LEAD, 1)[1].split("\n", 1)[0], "the line holds names only"
    rec = json.loads(_row(app).understood_json)
    assert rec["state"] == "answered" and rec["used"] == "first"
    assert rec["picks"] == [{"id": "pdf_arrange", "kind": "tool", "got": "none", "why": "budget"}]


@pytest.mark.asyncio
async def test_picks_that_got_a_place_or_were_already_held_are_recorded(desk):
    app, ws = desk
    model = Routing(["Nothing found."], picks=["history_search", "model_server_add"])
    # The user's own words already bring the history reader; the pick of the
    # model server tool joins behind a card.
    await _stream(app, _body(ws, "find what we said about the invoices earlier", thread_id=THREAD), model)
    assert "history_search" in model.offered[0] and "model_server_add" in model.offered[0]
    assert RT.NO_PLACE_LEAD not in model.systems[0], "nothing went without a place"
    assert "Already among your tools in this reply: `history_search`." in model.systems[0]
    rec = json.loads(_row(app).understood_json)
    assert rec["state"] == "answered" and rec["used"] == "first"
    assert rec["picks"] == [
        {"id": "history_search", "kind": "tool", "got": "none", "why": "already"},
        {"id": "model_server_add", "kind": "tool", "got": "asks"},
    ]


@pytest.mark.asyncio
async def test_a_reader_that_joins_is_recorded_ready_to_use(desk):
    app, ws = desk
    model = Routing(["Hello."], picks=["history_search"])
    # Worded so the word rules bring no tool (route-first's own phrase).
    from tests.test_route_first_v1489 import ASK as QUIET

    await _stream(app, _body(ws, QUIET, thread_id=THREAD), model)
    assert "history_search" in model.offered[0]
    rec = json.loads(_row(app).understood_json)
    assert rec["picks"] == [{"id": "history_search", "kind": "tool", "got": "ready"}], rec


def _routed(app, ids: list) -> RT.Routed:
    _text, by_id = RT.catalog(app.state.platform)
    return RT.Routed(entries=[by_id[i] for i in ids], provider="claude-cli", model="haiku", seconds=0.4)


def _lists(p, ctx, **over) -> dict:
    lists = dict(armed=[NAME], auto_armed=[NAME], ask_armed=[], tool_specs=p.registry.specs([NAME]),
                 overrides={NAME: "allow"}, armed_grant={NAME}, ctx=ctx, found_asks=set(), can_ask=True,
                 max_tools=6)
    lists.update(over)
    return lists


@pytest.mark.parametrize("over, code", [
    ({"tool_ceiling": {NAME}}, "surface"),
    ({"low_trust": True}, "low_trust"),
])
def test_a_reason_the_join_used_to_leave_unsaid_is_said_for_a_pick(desk, over, code):
    app, _ws = desk
    p = app.state.platform
    ctx = SimpleNamespace(session_id="chat", turn_id=f"turn-if2-{code}")
    body = SimpleNamespace(auto_tools=True, granted_tools=[])
    routed = _routed(app, ["agent_create"])
    text = RT.join_routed(SimpleNamespace(platform=p), body, routed, **_lists(p, ctx, **over))
    assert f"`agent_create` did not join: {J.WHY_CODES[code]}." in text, text
    ((_entry, tool, got, why),) = RT.outcomes(routed)
    assert (tool, got, why) == ("agent_create", J.GOT_NONE, code)


def test_the_join_itself_names_a_routed_pick_it_passed_over(desk):
    """At a tool round's end the lane's own join takes the routing call's
    rows (``note_late``), with no safety net after it: the join must name a
    routed pick it passes over for a reason it used to leave unsaid."""
    from iron_jarvis.daemon import chat_turn as CT

    app, _ws = desk
    p = app.state.platform
    ctx = SimpleNamespace(session_id="chat", turn_id="turn-if2-join")
    routed = _routed(app, ["agent_create"])
    _lines, rows = RT._lines_and_rows(SimpleNamespace(platform=p), routed, [NAME])
    assert rows and all(r.get(J.ROUTED) for r in rows)
    J.FOUND.note(J.turn_key(ctx), rows)
    msgs = [LLMMessage(role="tool", tool_call_id="c1", name="list_files", content="a.txt")]
    lists = _lists(p, ctx, tool_ceiling={NAME})
    lists.pop("max_tools")
    CT.join_found_tools(SimpleNamespace(platform=p), SimpleNamespace(auto_tools=True, granted_tools=[]),
                        tools_used=[], msgs=msgs, **lists)
    assert "`agent_create` did not join: " + J.WHY_SURFACE + "." in msgs[-1].content, msgs[-1].content
    assert J.FOUND.fates(J.turn_key(ctx))["agent_create"] == (J.GOT_NONE, "surface")


def test_a_fourth_pick_past_the_places_is_said(desk):
    app, _ws = desk
    p = app.state.platform
    ctx = SimpleNamespace(session_id="chat", turn_id="turn-if2-places")
    body = SimpleNamespace(auto_tools=True, granted_tools=[])
    routed = _routed(app, ["agent_create", "goal_add", "schedule_create", "reflex_create"])
    text = RT.join_routed(SimpleNamespace(platform=p), body, routed, **_lists(p, ctx))
    got = {tool: (g, w) for _e, tool, g, w in RT.outcomes(routed)}
    assert got["reflex_create"] == (J.GOT_NONE, "places"), got
    assert "`reflex_create` did not join: " + J.WHY_PLACES + "." in text, text
    assert [t for t, (g, _w) in got.items() if g == J.GOT_ASKS] == ["agent_create", "goal_add", "schedule_create"]


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_a_pick_that_arrives_after_the_reply_began_is_told_in_a_note_of_iron_jarvis(desk, monkeypatch, lane):
    """Both lanes hand their own tool limit to the late note (lock-step): a
    lane that dropped it would say "not among this reply's tools" instead of
    the full limit."""
    app, ws = desk
    _quick_head_start(monkeypatch)
    _weak(app, monkeypatch)
    (ws / "notes.txt").write_text("hello\n", encoding="utf-8")

    def first(m):
        m.gate.set()  # the understanding step answers while this round's tool runs
        return _call(1, "list_files", path=".")

    from tests.test_route_first_v1489 import routing_in_before_the_round_ends

    routing_in_before_the_round_ends(app, monkeypatch, "list_files")
    model = Slow([first, "Done."], picks=["pdf_arrange"])
    await (_stream if lane == "stream" else _post)(app, _weak_body(ws), model)
    assert "pdf_arrange" not in " ".join(model.systems[0].split(RT.NO_PLACE_LEAD)[1:]), "not known yet"
    said = model.user_texts[1][-1]
    assert said.startswith(RT.LATE_NO_PLACE_LEAD), said
    assert "`pdf_arrange` did not join: " + J.WHY_BUDGET + "." in said, said
    rec = json.loads(_row(app).understood_json)
    assert rec["state"] == "answered" and rec["used"] == "round"
    assert rec["picks"] == [{"id": "pdf_arrange", "kind": "tool", "got": "none", "why": "budget"}]


# =========================================================================== #
# when the step did not run, or did not answer
# =========================================================================== #
@pytest.mark.asyncio
async def test_a_reply_the_step_did_not_run_for_says_why(desk):
    app, ws = desk
    app.state.platform.config.capability_route = False
    model = Routing(["Hello."], picks=["pdf_arrange"])
    await _stream(app, _body(ws, ASK, thread_id=THREAD), model)
    assert model.route_calls == []
    assert json.loads(_row(app).understood_json) == {"v": 1, "state": "off", "why": "setting"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, state, why", [
    ("raises", "failed", "error"),
    ("demo", "failed", "demo"),
    ("garbage", "failed", "unreadable"),
    ("empty", "empty", None),
])
async def test_an_answer_that_could_not_be_used_is_recorded_as_such(desk, kind, state, why):
    app, ws = desk
    kw: dict = {"picks": ["pdf_arrange"]}
    if kind == "raises":
        kw["fail"] = RuntimeError("provider down")
    elif kind == "demo":
        kw["served"] = "mock"
    elif kind == "garbage":
        kw["raw"] = "I think the user wants a file put together."
    else:
        kw["picks"] = []
    model = Routing(["Hello."], **kw)
    await _stream(app, _body(ws, ASK, thread_id=THREAD), model)
    rec = json.loads(_row(app).understood_json)
    assert rec["state"] == state and rec.get("why") == why, rec


# =========================================================================== #
# never the user's words
# =========================================================================== #
@pytest.mark.asyncio
async def test_the_users_words_are_never_kept_in_the_record(desk, monkeypatch):
    app, ws = desk
    _body_, model, _s, _e = await _weak_turn(
        app, ws, monkeypatch, picks=["pdf_arrange", ASK, f"{OWN_WORD}_merge", "quarterly reports"])
    raw = _row(app).understood_json
    rec = json.loads(raw)
    assert rec["unknown"] == 3, rec
    lowered = raw.lower()
    for word in (OWN_WORD.lower(), "quarterly", "reports", "together"):
        assert word not in lowered, (word, raw)
    # Only ids of Iron Jarvis's own list, codes, counts and a time.
    _text, by_id = RT.catalog(app.state.platform)
    assert all(p["id"] in by_id for p in rec["picks"])
    # Release 4 (moved on purpose): ``wait`` (numbers and flags: how long the
    # reply waited for the step) and ``gave_way`` (ids of the app's own tools).
    assert set(rec) <= {"v", "state", "why", "used", "secs", "picks", "unknown", "touched", "wait", "gave_way"}
    assert set(rec.get("wait") or {}) <= {"own", "max", "secs", "in"}


def test_a_name_off_the_list_is_counted_and_never_kept():
    first = SimpleNamespace(task=None, used=True, when="first", why={})
    holder = U.Understood()

    class Done:
        def done(self):
            return True

        def cancelled(self):
            return False

        def result(self):
            return RT.Routed(entries=[], unknown=2, nothing=False, seconds=1.0)

    first.task = Done()
    holder.route = first
    rec = holder.record()
    assert rec == {"v": 1, "state": "empty", "secs": 1.0, "unknown": 2}


# =========================================================================== #
# it survives a restart; an older database gains the column
# =========================================================================== #
@pytest.mark.asyncio
@pytest.mark.parametrize("runner", ["as_it_comes", "slower_than_the_products_wait"])
async def test_the_record_survives_a_restart(desk, monkeypatch, runner):
    app, ws = desk
    if runner == "slower_than_the_products_wait":
        _slower_than_the_products_wait(monkeypatch)
    body, _model, start, end = await _weak_turn(app, ws, monkeypatch)
    engine = app.state.platform.engine
    _save_chat(engine, body, start=start, end=end)
    db_path = app.state.platform.config.db_path
    engine.dispose()
    again = open_db(db_path)
    try:
        out = FRR.build_report(again, thread_id=THREAD, turn_id=body["turn_id"], version="1.0.0", os_name="Test OS")
    finally:
        again.dispose()
    assert "1. pdf_arrange (tool): no place: " + J.WHY_BUDGET + "." in _section(out["text"])


def test_a_database_older_than_the_column_gains_it(tmp_path):
    from sqlalchemy import text

    path = tmp_path / "old.db"
    engine = open_db(path)
    with engine.begin() as conn:
        conn.execute(text('ALTER TABLE "agentrun" DROP COLUMN "understood_json"'))
        cols = {r[1] for r in conn.execute(text('PRAGMA table_info("agentrun")'))}
    assert "understood_json" not in cols
    engine.dispose()
    engine = open_db(path)
    try:
        with engine.begin() as conn:
            cols = {r[1] for r in conn.execute(text('PRAGMA table_info("agentrun")'))}
    finally:
        engine.dispose()
    assert "understood_json" in cols


# =========================================================================== #
# Local only still copies nothing
# =========================================================================== #
@pytest.mark.asyncio
async def test_a_local_only_chat_still_copies_nothing(desk, monkeypatch):
    app, ws = desk
    body, _model, start, end = await _weak_turn(app, ws, monkeypatch)
    engine = app.state.platform.engine
    assert _row(app).understood_json, "the record is there to leak"
    _save_chat(engine, body, start=start, end=end, setup={"local_only": True})
    out = FRR.build_report(engine, thread_id=THREAD, turn_id=body["turn_id"], version="1.0.0", os_name="Test OS")
    assert out["text"] == FRR.CHAT_LOCAL_ONLY
    assert "pdf_arrange" not in out["text"] and U.HEADING not in out["text"]


def test_a_late_note_needs_a_round_with_tool_results(desk):
    """The late note goes after a round's tool results, never elsewhere."""
    app, _ws = desk
    p = app.state.platform
    ctx = SimpleNamespace(session_id="chat", turn_id="turn-if2-late")
    routed = _routed(app, ["pdf_arrange"])
    msgs = [LLMMessage(role="user", content="hi")]
    assert RT.note_late(SimpleNamespace(platform=p), routed, armed=[], msgs=msgs, ctx=ctx, ceiling=3,
                        max_tools=6) is False
    assert len(msgs) == 1
    msgs.append(LLMMessage(role="tool", tool_call_id="c1", name="list_files", content="a.txt"))
    RT.note_late(SimpleNamespace(platform=p), routed, armed=[], msgs=msgs, ctx=ctx, ceiling=3, max_tools=6)
    assert msgs[-1].role == "user" and "`pdf_arrange` did not join: " + J.WHY_BUDGET in msgs[-1].content


# =========================================================================== #
# a page step this PC no longer needs wanted no place: recorded, never told
# =========================================================================== #
def _a_page(app) -> str:
    _text, by_id = RT.catalog(app.state.platform)
    return next(i for i, e in sorted(by_id.items()) if e.kind == "page")


@pytest.mark.parametrize("armed", [[NAME], []])
def test_a_page_step_this_pc_does_not_need_is_recorded_but_not_told(desk, monkeypatch, armed):
    from iron_jarvis.capability_search import tool as T

    app, _ws = desk
    p = app.state.platform
    page = _a_page(app)
    monkeypatch.setattr(T, "_not_needed", lambda entry: entry.id == page)
    ctx = SimpleNamespace(session_id="chat", turn_id=f"turn-if2-notneeded-{len(armed)}")
    body = SimpleNamespace(auto_tools=True, granted_tools=[])
    routed = _routed(app, [page])
    lists = _lists(p, ctx, armed=list(armed), ceiling=3)
    for found_text in (True, False):
        assert RT.join_routed(SimpleNamespace(platform=p), body, routed, found_text=found_text, **lists) == ""
    assert RT.told_line(routed) == ""
    ((_entry, _tool, got, why),) = RT.outcomes(routed)
    assert (got, why) == (J.GOT_NONE, "not_needed")


@pytest.mark.asyncio
async def test_a_reply_whose_only_pick_is_a_step_not_needed_is_not_asked_again(desk, monkeypatch):
    """The end-of-reply path asks the model again only when there is
    something to say: a page step this PC no longer needs is not."""
    from iron_jarvis.capability_search import tool as T
    from iron_jarvis.daemon import chat_turn as CT

    app, _ws = desk
    p = app.state.platform
    page = _a_page(app)
    monkeypatch.setattr(T, "_not_needed", lambda entry: entry.id == page)
    routed = _routed(app, [page])

    async def wait():
        return routed

    route = SimpleNamespace(used=False, wait=wait, bill=lambda tally: (0, 0, 0))
    ctx = SimpleNamespace(session_id="chat", turn_id="turn-if2-notneeded-end")
    lists = _lists(p, ctx)
    lists.pop("max_tools")
    note, _used = await CT.route_first_at_end(route, SimpleNamespace(platform=p),
                                              SimpleNamespace(auto_tools=True, granted_tools=[]),
                                              wanted=True, tally=None, **lists)
    assert note == "", note


def test_a_chat_whose_own_tool_list_leaves_the_lookup_out_says_so(desk):
    """The chat's own list of tools (``tool_ceiling``) is read before the
    tool limit is guessed at."""
    app, _ws = desk
    p = app.state.platform
    ctx = SimpleNamespace(session_id="chat", turn_id="turn-if2-ceiling")
    routed = _routed(app, ["pdf_arrange"])
    text = RT.join_routed(SimpleNamespace(platform=p), SimpleNamespace(auto_tools=True, granted_tools=[]),
                          routed, **_lists(p, ctx, armed=["list_files"], ceiling=3,
                                           tool_ceiling=frozenset({"list_files"})))
    assert "`pdf_arrange` did not join: " + J.WHY_SURFACE + "." in text, text
    ((_entry, _tool, got, why),) = RT.outcomes(routed)
    assert (got, why) == (J.GOT_NONE, "surface")


@pytest.mark.asyncio
async def test_a_late_pick_in_a_chat_whose_tool_list_leaves_the_lookup_out_is_told_why(desk, monkeypatch):
    """The stream lane hands its own ``tool_ceiling`` to the late note: a
    chat surface whose tool list leaves the lookup out (the browser
    sidebar's) says so, not "not among this reply's tools"."""
    from iron_jarvis.daemon.routes.chat import stream_chat_turn
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
    from tests.test_route_first_v1489 import routing_in_before_the_round_ends

    app, ws = desk
    p = app.state.platform
    _quick_head_start(monkeypatch)
    (ws / "notes.txt").write_text("hello\n", encoding="utf-8")

    def first(m):
        m.gate.set()
        return _call(1, "list_files", path=".")

    routing_in_before_the_round_ends(app, monkeypatch, "list_files")
    model = Slow([first, "Done."], picks=["pdf_arrange"])
    monkeypatch.setattr(p.router, "stream", model.stream)
    monkeypatch.setattr(p.router, "complete", model.complete)
    ceiling = frozenset({"list_files"})
    body = ChatBody(**_body(ws, ASK, tools=["list_files"], thread_id=THREAD))
    gen = await stream_chat_turn(p, BUILTIN_PERSONAS, body, tool_ceiling=ceiling, arm_family=ceiling)
    async for _ in gen:
        pass
    model.gate.set()
    # Intent-first release 4 (moved on purpose): a surface whose own tool list
    # leaves the lookup out is not asked the question at all (nothing it
    # names could ever join there: ``route.OFF_SURFACE``,
    # tests/test_intent_first_if4.py proof 6), so there is no late pick to
    # tell. The join's own words for such a pick stay pinned above
    # (``test_a_chat_whose_own_tool_list_leaves_the_lookup_out_says_so``).
    assert len(model.route_calls) == 0, "the understanding step was not asked"
    assert not any("pdf_arrange" in t for texts in model.user_texts for t in texts)
