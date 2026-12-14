"""H-34 part A (fix release after 40-c): Your day keeps the wall between
clients.

``changes_list`` tells a turn the day as it happened (40-c, ``story: true``)
and the day's changes by place (40-a, without ``story``). Every other reader
of past work asks the TURN's client wall (``wall.current()``, which the chat
lanes and the agent runtime set from the owner's own words: ``work_history``
13-a, the usage tool, the scoreboard, history search); these did not. Two
made-up clients, Larkspur and Mossgiel: in a chat in Larkspur's folder the
wall says Mossgiel's folder may not be told, yet the day named Mossgiel's
chat, run, schedule, workflow, report and change.

Pinned here, each through the REAL wall (``wall.turn_wall``, as the lanes
build it) and the real tool:

* every kind of entry of the story (what was asked, a run, a schedule's run,
  a workflow, a report, a change) of the other client's work is left out and
  COUNTED in a sentence that names nobody (13-a's way), while the turn's own
  client's work and work of nobody's are told;
* 40-a's day without ``story`` (by place, the last hours, one run, the day's
  runs named when none started near the time) leaves the same out;
* both chat lanes, an agent run (the runtime sets the wall), another app's
  task (``outside``: told nothing that has an owner), the phone (13-a/13-c:
  only work of clients the owner's own message named, and no title that names
  a client it did not), and a wall that cannot be read (fails closed);
* the person's own page (Activity › Your day) keeps every name.

The day is pinned by stamping the rows' times (an injected clock, never a
sleep). Client names are made up.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, ChatThreadRecord, ToolInvocation
from iron_jarvis.providers import failure_words
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.settings import records_day as RD
from iron_jarvis.settings import records_story as RS
from iron_jarvis.workflows.models import WorkflowRunRecord
from iron_jarvis.workmap.clients import store as client_store
from iron_jarvis.workmap.clients import wall
from tests.test_chat_history_tools_v14350 import _ctx
from tests.test_leap40a_day_changes import _app, _local_utc, _run, _sent, _stamp, _write
from tests.test_leap40c_day_story import _ended, _event, _started

ASK = "What did you do today?"
KINDS = ("chat", "report", "run", "schedule", "workflow", "change")
#: What each kind of Mossgiel's work would tell, if the wall let it through.
#: None of these names the client: only its FOLDER makes it Mossgiel's.
MOSSGIEL_NAMES = {
    "chat": ("Kiln glaze trials",),
    "report": ("Clay supplier notes",),
    "run": ("Sort the kiln photos",),
    "schedule": ("Weekly firing check",),
    "workflow": ("Glaze order round",),
    "change": ("Studio shelves", "shelf-list"),
}
ALL_MOSSGIEL = tuple(n for names in MOSSGIEL_NAMES.values() for n in names)


def _chat_in(p, tid: str, title: str, folder: Path | None) -> None:
    setup = json.dumps({"workspace_dir": str(folder)}) if folder is not None else ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=tid, title=title, setup_json=setup))
        db.commit()


def _asked(p, tid: str, at) -> None:
    with session_scope(p.engine) as db:
        db.add(AgentRun(session_id="chat", thread_id=tid, created_at=at, finished_at=at + timedelta(seconds=30)))
        db.commit()


def _stamp_thread(p, aid: str, tid: str) -> None:
    with session_scope(p.engine) as db:
        inv = db.get(ToolInvocation, aid)
        inv.thread_id = tid
        db.add(inv)
        db.commit()


async def _seed(tmp_path, kinds=KINDS):
    """Larkspur and Mossgiel (two made-up clients, each with its folder), a
    folder of nobody's, and the day: Larkspur's chat, a chat with no folder,
    and Mossgiel's work of each kind in ``kinds``."""
    app, p = _app(tmp_path)
    day = RD.today_local()
    at = lambda h, m=0, s=0: _local_utc(day, h, m, s)  # noqa: E731
    work = tmp_path / "Work"
    lark, moss, plain = work / "Larkspur", work / "Mossgiel", work / "Odd jobs"
    for f in (lark, moss, plain):
        f.mkdir(parents=True)
    client_store.create(p, folder=str(lark), name="Larkspur")
    client_store.create(p, folder=str(moss), name="Mossgiel")
    s = SimpleNamespace(app=app, p=p, day=day, at=at, lark=lark, moss=moss, plain=plain, ids={})
    # Larkspur's own chat, and a chat with no folder: always told in Larkspur's chat.
    _chat_in(p, "chat_lark", "Hedge plan", lark)
    _asked(p, "chat_lark", at(8, 0))
    _chat_in(p, "chat_plain", "Shop list", None)
    _asked(p, "chat_plain", at(8, 30))
    if "chat" in kinds:
        _chat_in(p, "chat_moss", "Kiln glaze trials", moss)
        _asked(p, "chat_moss", at(9, 0))
    if "report" in kinds:
        _chat_in(p, "chat_moss_rep", "Clay supplier notes", moss)
        _event(p, "chat.thread_updated", at(9, 30), thread_id="chat_moss_rep", who="report", entries=1)
    if "run" in kinds:
        sid = _started(p, "Sort the kiln photos", at(10, 0), ws=moss)
        _ended(p, sid, at(10, 10))
        s.ids["run"] = sid
    if "schedule" in kinds:
        sid = _started(p, "check the kiln", at(11, 0), origin="schedule:Weekly firing check", ws=moss)
        _ended(p, sid, at(11, 5))
        s.ids["schedule"] = sid
    if "workflow" in kinds:
        step = _started(p, "step one", at(12, 0), origin="workflow:Glaze order round", ws=moss)
        with session_scope(p.engine) as db:
            db.add(WorkflowRunRecord(id="wfr_moss", workflow_name="Glaze order round", status="completed",
                                     session_ids_json=json.dumps([step])))
            db.commit()
        _event(p, "workflow.completed", at(12, 10), workflow="Glaze order round", status="completed",
               run_id="wfr_moss")
    if "change" in kinds:
        _chat_in(p, "chat_moss_chg", "Studio shelves", moss)
        w = await _write(p, moss, "chat", "shelf-list.txt", "six shelves\n")
        _stamp(p, [w], at(13, 0))
        _stamp_thread(p, w, "chat_moss_chg")
        s.ids["change"] = w
    return s


def _larkspur_turn(s):
    """The wall as the lanes build it for a chat in Larkspur's folder."""
    return wall.turn_wall(s.p.engine, str(s.lark), ASK)


async def _told(s, args=None, *, turn=None) -> tuple[str, dict]:
    with wall.turn_scope(turn if turn is not None else _larkspur_turn(s)):
        res = await s.p.registry.get("changes_list").execute(
            dict(args if args is not None else {"story": True}), _ctx(s.p, s.lark))
    assert res.ok, res.error
    return res.output, res.data or {}


# --------------------------------------------------------------------------- #
# 1. each kind of the story, in a chat in the other client's folder
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_wall_says_the_other_clients_folder_may_not_be_told(tmp_path):
    """The proof the brief starts from: the wall itself refuses Mossgiel's
    folder to a chat in Larkspur's."""
    s = await _seed(tmp_path, kinds=())
    turn, cmap = wall.turn_and_map(s.p.engine, str(s.lark), ASK)
    assert turn.ok and turn.client is not None
    assert wall.may_tell(turn, cmap, folder=str(s.moss)) is False
    assert wall.may_tell(turn, cmap, folder=str(s.lark)) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", KINDS)
async def test_each_kind_of_the_other_clients_day_is_left_out_and_counted(tmp_path, kind):
    s = await _seed(tmp_path, kinds=(kind,))
    out, data = await _told(s)
    told = out + json.dumps(data)
    for name in MOSSGIEL_NAMES[kind]:
        assert name not in told, (kind, name, out)
    # the turn's own client's work and work of nobody's are told
    assert "“Hedge plan”" in out and "“Shop list”" in out, out
    # what was left out is counted, naming nobody
    assert data.get("left_out") == 1, (kind, data)
    assert "1 entry from other clients' work was left out of this client's chat." in out, out
    assert "Mossgiel" not in told and "Larkspur" not in told, out
    # the person's own page keeps every name
    page = TestClient(s.app).get("/changes/day", params={"date": "today", "story": "1"}).json()
    for name in MOSSGIEL_NAMES[kind]:
        assert name in json.dumps(page["story"]), (kind, name)


@pytest.mark.asyncio
async def test_a_day_with_nothing_this_chat_may_be_told_never_says_nothing_happened(tmp_path):
    """Only the other client's work on the day: the answer counts it, and
    never says nothing is recorded (a made-up negative)."""
    s = await _seed(tmp_path, kinds=("run",))
    with session_scope(s.p.engine) as db:
        for tid in ("chat_lark", "chat_plain"):
            for r in db.exec(select(AgentRun).where(AgentRun.thread_id == tid)):
                db.delete(r)
        db.commit()
    out, data = await _told(s)
    assert "Nothing is recorded" not in out, out
    assert "Sort the kiln photos" not in out and data.get("left_out") == 1, out
    assert "1 entry from other clients' work was left out of this client's chat." in out, out


# --------------------------------------------------------------------------- #
# 2. 40-a's day without story: by place, the last hours, one run
# --------------------------------------------------------------------------- #
async def _changes_day(tmp_path):
    s = await _seed(tmp_path, kinds=("change",))
    at = s.at
    mend = _run(s.p, "Mend the pug mill", at=at(14, 0), ws=s.moss)
    w_moss = await _write(s.p, s.moss, mend, "pug-mill.txt", "new belt\n")
    _stamp(s.p, [w_moss], at(14, 5))
    sent = _sent(s.p, mend, "notify", at(14, 6))
    trim = _run(s.p, "Trim the hedge", at=at(15, 0), ws=s.lark)
    w_lark = await _write(s.p, s.lark, trim, "hedge.txt", "trimmed\n")
    _stamp(s.p, [w_lark], at(15, 5))
    s.ids.update(mend=mend, w_moss=w_moss, sent=sent, trim=trim, w_lark=w_lark)
    return s


MOSS_CHANGE_NAMES = ("Mend the pug mill", "pug-mill", "Studio shelves", "shelf-list")


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"date": "today"}, {}, {"hours": 720}])
async def test_the_day_by_place_leaves_out_the_other_clients_run_and_changes(tmp_path, args):
    s = await _changes_day(tmp_path)
    out, data = await _told(s, args)
    told = out + json.dumps(data)
    for name in MOSS_CHANGE_NAMES:
        assert name not in told, (args, name, out)
    for aid in (s.ids["w_moss"], s.ids["sent"], s.ids["change"]):
        assert aid not in told, (args, aid, out)
    assert s.ids["w_lark"] in out and "hedge.txt" in out, out
    # the chat change, the run's change and its sent message: three left out
    assert data.get("left_out") == 3, (args, data)
    assert "3 entries from other clients' work were left out of this client's chat." in out, out


@pytest.mark.asyncio
async def test_what_cannot_be_undone_is_never_said_to_be_none_when_the_wall_kept_some_back(tmp_path):
    """The review's probe: Mossgiel's run sent a message. Listed by place in
    Larkspur's chat, the list never says there was nothing that cannot be
    undone (the wall kept that message back, and the count says so); by one
    kind, only what this chat may be told is counted, never Mossgiel's."""
    from iron_jarvis.settings import records_history as RH

    s = await _changes_day(tmp_path)
    out, data = await _told(s, {"date": "today"})
    assert RH.NONE_CANNOT_NOTE not in out, out
    assert "3 entries from other clients' work were left out of this client's chat." in out, out
    out, data = await _told(s, {"date": "today", "kind": "file"})
    assert "can't be undone" not in out and RH.NONE_CANNOT_NOTE not in out, out
    assert "This list holds file changes only." in out, out
    # Larkspur's own run sends a message too: counted alone, never with Mossgiel's.
    _sent(s.p, s.ids["trim"], "notify", s.at(15, 6))
    out, data = await _told(s, {"date": "today", "kind": "file"})
    assert "This list holds file changes only. 1 action " in out and "can't be undone" in out, out
    assert "2 actions" not in out, out
    out, data = await _told(s, {"date": "today"})
    assert RH.CANNOT_NOTE in out and RH.NONE_CANNOT_NOTE not in out, out


async def _crowded_day(tmp_path):
    """Larkspur's run changed hedge.txt early; Mossgiel's run changed three
    files later the same day (the review's probe)."""
    s = await _seed(tmp_path, kinds=())
    trim = _run(s.p, "Trim the hedge", at=s.at(8, 0), ws=s.lark)
    w_lark = await _write(s.p, s.lark, trim, "hedge.txt", "trimmed\n")
    _stamp(s.p, [w_lark], s.at(8, 5))
    mend = _run(s.p, "Mend the pug mill", at=s.at(14, 0), ws=s.moss)
    moss = [await _write(s.p, s.moss, mend, f"belt-{i}.txt", "new belt\n") for i in range(3)]
    _stamp(s.p, moss, s.at(14, 5))
    s.ids.update(trim=trim, w_lark=w_lark, mend=mend)
    return s


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"date": "today", "limit": 2}, {"limit": 2}, {"date": "today", "limit": 1}])
async def test_the_other_clients_newer_changes_never_crowd_this_clients_out_of_a_short_list(tmp_path, args):
    """H-34 review 2: the wall is applied to every row read for the time,
    BEFORE the list is cut to ``limit``. It was applied after, so a later
    run of Mossgiel's filled the list and Larkspur's own change was said to
    be none that "can be listed here" (a made-up negative)."""
    s = await _crowded_day(tmp_path)
    out, data = await _told(s, args)
    told = out + json.dumps(data)
    assert s.ids["w_lark"] in out and "hedge.txt" in out, (args, out)
    assert "can be listed here" not in out, (args, out)
    assert data.get("count") == 1 and data.get("total") == 1 and data.get("more") is False, (args, data)
    assert "(1 of 1)" in out, (args, out)
    for name in ("belt-", "Mend the pug mill"):
        assert name not in told, (args, name, out)
    assert data.get("left_out") == 3, (args, data)
    assert "3 entries from other clients' work were left out of this client's chat." in out, (args, out)


@pytest.mark.asyncio
async def test_a_walled_list_that_read_only_the_newest_never_says_none_can_be_listed(tmp_path, monkeypatch):
    """Past the rows one list reads (``_SCAN_ROWS``), the wall could not
    look: an answer with nothing it may tell then says more were made than
    were read, never that none can be listed."""
    from iron_jarvis.settings import records_history as RH

    s = await _crowded_day(tmp_path)
    monkeypatch.setattr(RH, "_SCAN_ROWS", 2)
    out, data = await _told(s, {"date": "today"})
    assert s.ids["w_lark"] not in out, out
    assert not out.startswith("No changes"), out
    assert RH.WALLED_MORE.format(noun="change", span=f"on {RD.day_words(s.day)}") in out, out
    assert data.get("more") is True and data.get("left_out") == 2, data
    # A later change of Larkspur's is read: listed, its total a floor.
    w_late = await _write(s.p, s.lark, s.ids["trim"], "hedge-late.txt", "trimmed again\n")
    _stamp(s.p, [w_late], s.at(16, 0))
    out, data = await _told(s, {"date": "today"})
    assert w_late in out and "(1 of at least 1)" in out and data.get("more") is True, out


@pytest.mark.asyncio
async def test_the_other_clients_newer_entries_never_crowd_this_clients_out_of_the_story(tmp_path, monkeypatch):
    """The same for the day in order: the wall reads every entry the day
    gave BEFORE the newest ``STORY_MAX`` are kept, so a later run of
    Mossgiel's never leaves Larkspur's chat told "nothing can be listed"."""
    s = await _seed(tmp_path, kinds=("chat", "run"))
    monkeypatch.setattr(RS, "STORY_MAX", 2)
    out, data = await _told(s)
    assert "“Hedge plan”" in out and "“Shop list”" in out, out
    assert RS.NOTHING_HERE.split("{", 1)[0] not in out, out
    told = out + json.dumps(data)
    for name in ("Kiln glaze trials", "Sort the kiln photos"):
        assert name not in told, (name, out)
    assert data.get("left_out") == 2, data
    # The page keeps its own cap: the newest two, every name.
    page = TestClient(s.app).get("/changes/day", params={"date": "today", "story": "1"}).json()
    assert len(page["story"]) == 2 and "Sort the kiln photos" in json.dumps(page["story"]), page["story"]


@pytest.mark.asyncio
async def test_a_walled_story_never_sends_the_turn_to_the_page_for_what_the_page_does_not_show(tmp_path, monkeypatch):
    """Walled before the cap, the turn's list can reach further back than the
    page's own newest ``STORY_MAX``: what it was not told of those is said
    as more than is listed, never "on Activity › Your day"."""
    s = await _seed(tmp_path, kinds=("chat", "run"))
    monkeypatch.setattr(RS, "STORY_MAX", 2)
    monkeypatch.setattr(RS, "TOLD_MAX", 1)
    out, data = await _told(s)
    assert "“Shop list”" in out and "Hedge plan" not in out, out
    assert "on Activity › Your day" not in out, out
    assert RS.MORE_TOLD in out, out
    # With the page's cap holding the whole day, the earlier entry IS on the page.
    monkeypatch.setattr(RS, "STORY_MAX", 4)
    out, _data = await _told(s)
    assert RS.EARLIER.format(n=1, ies="y", are="is") in out and RS.MORE_TOLD not in out, out


@pytest.mark.asyncio
async def test_a_story_that_read_only_the_newest_never_says_nothing_can_be_listed_alone(tmp_path, monkeypatch):
    """A day whose chat replies were more than one read takes
    (``CHAT_ROWS_MAX``): the wall kept back every reply read, so the answer
    says the day holds more than was read, never only that nothing can be
    listed."""
    s = await _seed(tmp_path, kinds=("chat",))
    monkeypatch.setattr(RS, "CHAT_ROWS_MAX", 1)
    out, data = await _told(s)
    assert "Hedge plan" not in out and "Kiln glaze trials" not in out, out
    assert RS.NOTHING_HERE_MORE.split("{", 1)[0] in out, out
    assert data.get("more") is True and data.get("left_out") == 1, data


@pytest.mark.asyncio
async def test_one_run_of_the_other_client_is_left_out_by_id_and_by_its_time(tmp_path):
    s = await _changes_day(tmp_path)
    for ref in (s.ids["mend"], "the 2 pm run"):
        out, data = await _told(s, {"run": ref})
        told = out + json.dumps(data)
        for name in MOSS_CHANGE_NAMES:
            assert name not in told, (ref, name, out)
        assert s.ids["w_moss"] not in told, (ref, out)
        assert "1 run from other clients' work was left out of this client's chat." in out, (ref, out)
    # The turn's own client's run is listed by its time as before.
    out, _data = await _told(s, {"run": "the 3 pm run"})
    assert "Trim the hedge" in out and s.ids["w_lark"] in out, out


@pytest.mark.asyncio
async def test_the_days_runs_named_when_none_started_near_the_time_leave_out_the_other_clients(tmp_path):
    s = await _changes_day(tmp_path)
    with wall.turn_scope(_larkspur_turn(s)):
        res = await s.p.registry.get("changes_list").execute({"run": "the 11:30 pm run"}, _ctx(s.p, s.lark))
    assert res.ok is False
    assert "“Trim the hedge”" in res.error, res.error
    assert "Mend the pug mill" not in res.error, res.error
    assert "1 run from other clients' work was left out of this client's chat." in res.error, res.error


@pytest.mark.asyncio
async def test_the_run_named_by_its_time_is_the_nearest_one_this_chat_may_be_told(tmp_path):
    """H-34 review 3: "the 2 pm run" is chosen THROUGH the wall. Mossgiel's
    run started at 2:05 pm and Larkspur's at 2:40 pm, both near 2 pm. The
    nearest was chosen first and the wall then refused it, so Larkspur's chat
    heard only a count; now it is told Larkspur's run, and Mossgiel's nearer
    one is counted. With only Mossgiel's run near the time, the count alone."""
    s = await _seed(tmp_path, kinds=())
    mend = _run(s.p, "Mend the pug mill", at=s.at(14, 5), ws=s.moss)
    w_moss = await _write(s.p, s.moss, mend, "pug-mill.txt", "new belt\n")
    _stamp(s.p, [w_moss], s.at(14, 10))
    trim = _run(s.p, "Trim the hedge", at=s.at(14, 40), ws=s.lark)
    w_lark = await _write(s.p, s.lark, trim, "hedge.txt", "trimmed\n")
    _stamp(s.p, [w_lark], s.at(14, 45))
    out, data = await _told(s, {"run": "the 2 pm run"})
    told = out + json.dumps(data)
    assert w_lark in out and "hedge.txt" in out and "Trim the hedge" in out, out
    for name in ("Mend the pug mill", "pug-mill", w_moss, mend):
        assert name not in told, (name, out)
    assert "1 run from other clients' work was left out of this client's chat." in out, out
    assert data.get("count") == 1 and data.get("left_out") == 1, data
    # Larkspur's run is 100 minutes from 1 pm, past RUN_NEAR_MIN: only
    # Mossgiel's started near it, so only the count is said.
    out, data = await _told(s, {"run": "the 1 pm run"})
    told = out + json.dumps(data)
    assert "hedge" not in told and "Mend the pug mill" not in told, out
    assert out == "1 run from other clients' work was left out of this client's chat.", out
    assert data.get("count") == 0 and data.get("left_out") == 1, data


@pytest.mark.asyncio
async def test_the_no_run_sentence_walls_the_days_runs_before_it_keeps_the_last_eight(tmp_path):
    """H-34 review 3: the day's runs named when none started near the time
    are the last eight THIS chat may be told. Cut to the last eight first,
    eight later runs of Mossgiel's left Larkspur's own run unnamed."""
    s = await _seed(tmp_path, kinds=())
    _run(s.p, "Trim the hedge", at=s.at(8, 0), ws=s.lark)
    for i in range(8):
        _run(s.p, f"Fire kiln load {i}", at=s.at(9 + i, 0), ws=s.moss)
    with wall.turn_scope(_larkspur_turn(s)):
        res = await s.p.registry.get("changes_list").execute({"run": "the 11:30 pm run"}, _ctx(s.p, s.lark))
    assert res.ok is False
    assert "Runs that day: “Trim the hedge” at " in res.error, res.error
    assert "Fire kiln load" not in res.error, res.error
    assert "8 runs from other clients' work were left out of this client's chat." in res.error, res.error


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"story": True}, {"date": "today"}])
async def test_a_local_only_name_stays_out_on_the_phone_and_for_another_app_where_it_may_be_recalled(
        tmp_path, args):
    """H-34: on the phone and in another app's task no Local only name is
    told (13-a: the phone's messaging service and another app are never on
    this network), even inside work that may recall Local only work. A
    Local only run in a folder of nobody's: its name is told off the phone,
    and on the phone and to another app only in the Local only words."""
    from iron_jarvis.providers import egress

    s = await _seed(tmp_path, kinds=())
    sid = _started(s.p, "Quince jam batch", s.at(10, 0), ws=s.plain, options={"local_only": True})
    w = await _write(s.p, s.plain, sid, "jars.txt", "six jars\n")
    _stamp(s.p, [w], s.at(10, 5))
    _ended(s.p, sid, s.at(10, 9))
    with egress.local_only_scope(True):
        off, _ = await _told(s, args)
        token = failure_words.mark_answers_the_phone(True)
        try:
            phone = await _told(s, args, turn=wall.turn_wall(s.p.engine, "", ASK))
        finally:
            failure_words.reset_answers_the_phone(token)
        outside = await _told(s, args, turn=wall.outside_and_map(s.p.engine)[0])
    assert "Quince jam batch" in off and w in off, off
    for where, (out, data) in (("phone", phone), ("another app", outside)):
        told = out + json.dumps(data)
        assert "Quince jam batch" not in told, (where, out)
        assert w in out and "Local only" in out, (where, out)


# --------------------------------------------------------------------------- #
# 3. another app's task, the phone, a wall that cannot be read
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_another_apps_task_is_told_nothing_that_has_an_owner(tmp_path):
    s = await _seed(tmp_path)
    turn, _cmap = wall.outside_and_map(s.p.engine)
    assert turn.outside
    out, data = await _told(s, turn=turn)
    told = out + json.dumps(data)
    for name in ALL_MOSSGIEL + ("Hedge plan",):
        assert name not in told, (name, out)
    assert "“Shop list”" in out, out
    assert data.get("left_out") == len(KINDS) + 1, data
    assert "entries for clients were left out: another app is told no client's work." in out, out


@pytest.mark.asyncio
async def test_a_helper_of_an_apps_task_working_in_the_clients_folder_is_walled_like_another_app(tmp_path):
    """``narrowed`` keeps ``outside``: a helper started inside an app's task
    of no client's folder, working in Larkspur's own folder, is still told
    none of Larkspur's work."""
    s = await _seed(tmp_path, kinds=())
    turn = replace(_larkspur_turn(s), outside=True)
    out, data = await _told(s, turn=turn)
    assert "Hedge plan" not in out and "“Shop list”" in out, out
    assert data.get("left_out") == 1, data


def _app_task(s, folder: Path):
    from iron_jarvis.core.models import Session
    from iron_jarvis.mcpserver.apps import APP_CLAUDE

    return Session(task="What did you do today?", origin=f"app:{APP_CLAUDE}", workspace_path=str(folder))


@pytest.mark.asyncio
async def test_an_apps_task_handed_in_is_walled_by_the_folder_it_works_in(tmp_path):
    """H-34 review 2: the wall the runtime builds for a task another app
    handed in (``run_client_wall``, 44-a). In a folder of no client's it is
    told nothing that has an owner; in Larkspur's own folder it keeps
    Larkspur's wall (its result then stays in Iron Jarvis, 44-a): told
    Larkspur's work and nobody's, never Mossgiel's."""
    from iron_jarvis.agents import runtime as RT

    s = await _seed(tmp_path, kinds=("chat", "run"))
    plain = await RT.run_client_wall(s.p, _app_task(s, s.plain))
    assert plain.outside and plain.owner is None, plain
    out, data = await _told(s, turn=plain)
    told = out + json.dumps(data)
    for name in ("Hedge plan", "Kiln glaze trials", "Sort the kiln photos"):
        assert name not in told, (name, out)
    assert "“Shop list”" in out, out
    assert "entries for clients were left out: another app is told no client's work." in out, out
    inside = await RT.run_client_wall(s.p, _app_task(s, s.lark))
    assert not inside.outside and inside.owner is not None, inside
    out, data = await _told(s, turn=inside)
    told = out + json.dumps(data)
    assert "“Hedge plan”" in out and "“Shop list”" in out, out
    for name in ("Kiln glaze trials", "Sort the kiln photos"):
        assert name not in told, (name, out)
    assert data.get("left_out") == 2, data
    assert "2 entries from other clients' work were left out of this client's chat." in out, out


@pytest.mark.asyncio
async def test_on_the_phone_only_clients_the_owners_message_named_and_no_title_naming_another(tmp_path):
    s = await _seed(tmp_path, kinds=("chat", "run"))
    _chat_in(s.p, "chat_lower", "notes for larkspur hedge", s.plain)
    _asked(s.p, "chat_lower", s.at(16, 0))
    phone_turn = wall.turn_wall(s.p.engine, "", "What did you do today for Mossgiel?")
    token = failure_words.mark_answers_the_phone(True)
    try:
        out, data = await _told(s, turn=phone_turn)
    finally:
        failure_words.reset_answers_the_phone(token)
    told = out + json.dumps(data)
    # Mossgiel was named by the owner's own message: its work is told
    assert "“Kiln glaze trials”" in out and "“Sort the kiln photos”" in out, out
    # Larkspur's work is not, nor a title that names Larkspur in any case
    assert "Hedge plan" not in told and "larkspur" not in told.lower(), out
    assert "“Shop list”" in out, out
    assert data.get("left_out") == 2, data
    assert "2 entries for clients were left out of this answer to the phone." in out, out
    # Off the phone, the same no-client turn is told the lower-case title
    # (the owner's words keep the capital rule; only the phone reads any case).
    off_out, _ = await _told(s, turn=phone_turn)
    assert "“notes for larkspur hedge”" in off_out, off_out


NO_CLIENT_LEFT = "for clients {was} left out of this chat; the user's own message did not name those clients."


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["no folder", "a folder of nobody's"])
async def test_a_chat_of_no_client_is_told_a_clients_work_only_when_the_owners_message_names_it(tmp_path, where):
    """H-34 review 4: a chat that belongs to no client (no folder, or a
    folder of nobody's) is the ordinary chat. Its wall (rule 4) tells a
    confirmed client's work only when the OWNER's own message names that
    client: "What did you do today?" leaves out every client's work, both
    Larkspur's and Mossgiel's, and counts it naming nobody; "...for
    Mossgiel?" (off the phone) brings Mossgiel's back and still leaves out
    Larkspur's."""
    s = await _seed(tmp_path)
    folder = "" if where == "no folder" else str(s.plain)
    ctx = _ctx(s.p, tmp_path if where == "no folder" else s.plain)
    tool = s.p.registry.get("changes_list")

    async def told(words: str) -> tuple[str, dict]:
        turn = wall.turn_wall(s.p.engine, folder, words)
        assert turn.ok and turn.owner is None and not turn.outside, turn
        with wall.turn_scope(turn):
            res = await tool.execute({"story": True}, ctx)
        assert res.ok, res.error
        return res.output, res.data or {}

    out, data = await told(ASK)
    said = out + json.dumps(data)
    for name in ALL_MOSSGIEL + ("Hedge plan",):
        assert name not in said, (where, name, out)
    assert "Mossgiel" not in said and "Larkspur" not in said, out
    assert "“Shop list”" in out, out
    assert data.get("left_out") == len(KINDS) + 1, (where, data)
    assert f"{len(KINDS) + 1} entries " + NO_CLIENT_LEFT.format(was="were") in out, out
    # The owner's own message names Mossgiel: Mossgiel's work is told again.
    out, data = await told("What did you do today for Mossgiel?")
    said = out + json.dumps(data)
    for name in ("Kiln glaze trials", "Clay supplier notes", "Sort the kiln photos", "Weekly firing check",
                 "Glaze order round"):
        assert f"“{name}”" in out, (where, name, out)
    assert "shelf-list.txt" in out, (where, out)
    assert "Hedge plan" not in said and "“Shop list”" in out, out
    assert data.get("left_out") == 1, (where, data)
    assert "1 entry " + NO_CLIENT_LEFT.format(was="was") in out, out


@pytest.mark.asyncio
async def test_on_the_phone_a_client_still_waiting_for_a_yes_is_not_told_either(tmp_path):
    """A chat in the home of a client the app noticed but the owner has not
    confirmed (Thornbury, waiting): the wall's rule 6 tells it to a chat of
    no client, the phone does not (13-a: only owners the message named)."""
    from iron_jarvis.workmap.models import CLIENT_PROPOSED, WorkClient

    s = await _seed(tmp_path, kinds=())
    thorn = tmp_path / "Work" / "Thornbury"
    thorn.mkdir()
    with session_scope(s.p.engine) as db:
        db.add(WorkClient(id="cl_thorn", name="Thornbury", name_key="thornbury", signature="thornbury",
                          status=CLIENT_PROPOSED, evidence_json=json.dumps({"homes": [{"folder": str(thorn)}]})))
        db.commit()
    client_store.bump_version()
    _chat_in(s.p, "chat_thorn", "Pottery orders", thorn)
    _asked(s.p, "chat_thorn", s.at(16, 0))
    turn = wall.turn_wall(s.p.engine, "", "What did you do today for Mossgiel?")
    off, _ = await _told(s, turn=turn)
    assert "“Pottery orders”" in off, off  # not on the phone: rule 6 tells it
    token = failure_words.mark_answers_the_phone(True)
    try:
        out, data = await _told(s, turn=turn)
    finally:
        failure_words.reset_answers_the_phone(token)
    assert "Pottery orders" not in out + json.dumps(data), out
    assert "“Shop list”" in out, out


@pytest.mark.asyncio
async def test_a_wall_that_cannot_be_read_tells_only_the_turns_own_folder(tmp_path, monkeypatch):
    s = await _seed(tmp_path)
    turn = _larkspur_turn(s)

    def unreadable(engine):
        raise RuntimeError("the client tables are busy")

    monkeypatch.setattr(client_store, "load_map", unreadable)
    out, data = await _told(s, turn=turn)
    told = out + json.dumps(data)
    for name in ALL_MOSSGIEL + ("Shop list",):
        assert name not in told, (name, out)
    assert "“Hedge plan”" in out, out
    assert "left out because the user's clients could not be read." in out, out


@pytest.mark.asyncio
@pytest.mark.parametrize("story", [True, False])
async def test_a_change_from_a_plain_chat_into_the_other_clients_folder_is_left_out(tmp_path, story):
    """A change made from a chat of no folder, into a file in Mossgiel's
    folder: its journal's absolute path makes it Mossgiel's work."""
    s = await _seed(tmp_path, kinds=())
    w = await _write(s.p, s.moss, "chat", "glaze-recipes.txt", "cone six\n")
    _stamp(s.p, [w], s.at(13, 30))
    out, data = await _told(s, {"story": True} if story else {"date": "today"})
    told = out + json.dumps(data)
    assert "glaze-recipes" not in told and w not in told, out
    assert data.get("left_out") == 1, data
    assert "1 entry from other clients' work was left out of this client's chat." in out, out


@pytest.mark.asyncio
@pytest.mark.parametrize("asked_from", ["no chat", "the other client's chat"])
async def test_a_workflow_whose_record_is_gone_is_never_told_by_its_name(tmp_path, monkeypatch, asked_from):
    """The review's probe: start-up keeps only the newest workflow runs, the
    events stay longer, so a day can hold a workflow whose record is gone.
    Its name alone never decides (it names no client): to a turn that may
    recall Local only work, in Larkspur's chat, it is told only as "A
    workflow ran"; one its event says was started from Mossgiel's chat is
    left out and counted."""
    from iron_jarvis.providers import egress

    monkeypatch.setattr(egress, "may_recall_local_only_chats", lambda *a, **k: True)
    s = await _seed(tmp_path, kinds=("workflow",))
    with session_scope(s.p.engine) as db:
        db.delete(db.get(WorkflowRunRecord, "wfr_moss"))
        db.commit()
    if asked_from != "no chat":
        _chat_in(s.p, "chat_moss_wf", "Glaze orders", s.moss)
        from iron_jarvis.core.models import EventRecord

        with session_scope(s.p.engine) as db:
            for ev in db.exec(select(EventRecord).where(EventRecord.type == "workflow.completed")):
                payload = json.loads(ev.payload_json or "{}")
                payload["chat_thread_id"] = "chat_moss_wf"
                ev.payload_json = json.dumps(payload)
                db.add(ev)
            db.commit()
    out, data = await _told(s)
    told = out + json.dumps(data)
    assert "Glaze order round" not in told, out
    if asked_from == "no chat":
        assert "A workflow ran" in out and data.get("left_out") == 0, (out, data)
    else:
        assert "A workflow ran" not in out and data.get("left_out") == 1, (out, data)
    # the person's own page keeps the name
    page = TestClient(s.app).get("/changes/day", params={"date": "today", "story": "1"}).json()
    assert "Glaze order round" in json.dumps(page["story"])


@pytest.mark.asyncio
async def test_a_change_whose_ledger_row_cannot_be_read_is_never_told(tmp_path, monkeypatch):
    """What cannot be attributed is refused (fail closed), never told as
    work of nobody's."""
    from iron_jarvis.settings import records_day_wall as DW

    s = await _seed(tmp_path, kinds=("change",))

    def unreadable(engine, ids):
        raise RuntimeError("the ledger is busy")

    monkeypatch.setattr(DW, "_ledger", unreadable)
    for args in ({"story": True}, {"date": "today"}):
        out, data = await _told(s, args)
        told = out + json.dumps(data)
        assert "Studio shelves" not in told and "shelf-list" not in told, (args, out)
        assert data.get("left_out") == 1, (args, data)


# --------------------------------------------------------------------------- #
# 4. both chat lanes, and an agent run
# --------------------------------------------------------------------------- #
def _scripted(platform, monkeypatch, calls):
    seen: dict = {"messages": [], "tools": [], "n": 0}

    def _next():
        n = seen["n"]
        seen["n"] += 1
        if n == 0:
            return LLMResponse(text="", tool_calls=list(calls), usage={"input_tokens": 3, "output_tokens": 1})
        return LLMResponse(text="Here is your day.", usage={"input_tokens": 3, "output_tokens": 1})

    async def fake_complete(*, system, messages, tools=None, **kw):
        from iron_jarvis.providers.router import RouteResult

        seen["messages"].append(list(messages))
        seen["tools"].append([t.get("name") for t in tools or []])
        return RouteResult(_next(), "mock", "mock")

    async def fake_stream(*, system, messages, tools=None, **kw):
        seen["messages"].append(list(messages))
        seen["tools"].append([t.get("name") for t in tools or []])
        resp = _next()
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.router, "stream", fake_stream)
    return seen


def _tool_text(seen) -> str:
    out = []
    for msgs in seen["messages"]:
        for m in msgs:
            role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
            content = m.get("content") if isinstance(m, dict) else getattr(m, "content", "")
            if role == "tool":
                out.append(str(content))
    return "\n".join(out)


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["post", "stream"])
async def test_a_real_chat_turn_in_the_clients_folder_is_walled_on_both_lanes(tmp_path, monkeypatch, lane):
    import iron_jarvis.daemon.chat_turn as CT

    monkeypatch.setattr(CT, "GROUNDING_SOFT_S", 60.0)
    s = await _seed(tmp_path)
    seen = _scripted(s.p, monkeypatch, [ToolCall("c1", "changes_list", {"story": True})])
    body = {"messages": [{"role": "user", "content": ASK}], "workspace_dir": str(s.lark), "auto_tools": True}
    r = TestClient(s.app).post("/chat" if lane == "post" else "/chat/stream", json=body)
    assert r.status_code == 200, r.text
    assert "changes_list" in seen["tools"][0], seen["tools"][0]
    told = _tool_text(seen)
    assert "“Hedge plan”" in told, (lane, told[:1500])
    for name in ALL_MOSSGIEL:
        assert name not in told, (lane, name, told[:1500])
    assert f"{len(KINDS)} entries from other clients' work were left out of this client's chat." in told, told


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["post", "stream"])
async def test_a_real_chat_turn_of_no_folder_is_told_only_the_clients_the_owners_message_names(
        tmp_path, monkeypatch, lane):
    """H-34 review 4, through both lanes: a chat with no folder asked
    "What did you do today for Mossgiel?" is told Mossgiel's work (the
    lane reads the name from the OWNER's message) and not Larkspur's,
    which is counted naming nobody."""
    import iron_jarvis.daemon.chat_turn as CT

    monkeypatch.setattr(CT, "GROUNDING_SOFT_S", 60.0)
    s = await _seed(tmp_path)
    seen = _scripted(s.p, monkeypatch, [ToolCall("c1", "changes_list", {"story": True})])
    body = {"messages": [{"role": "user", "content": "What did you do today for Mossgiel?"}], "auto_tools": True}
    r = TestClient(s.app).post("/chat" if lane == "post" else "/chat/stream", json=body)
    assert r.status_code == 200, r.text
    told = _tool_text(seen)
    assert "“Kiln glaze trials”" in told and "“Sort the kiln photos”" in told, (lane, told[:1500])
    assert "“Shop list”" in told and "Hedge plan" not in told, (lane, told[:1500])
    assert "1 entry " + NO_CLIENT_LEFT.format(was="was") in told, (lane, told[:1500])


@pytest.mark.asyncio
async def test_an_agent_run_in_the_clients_folder_is_walled_by_its_own_runtime(tmp_path):
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.runtime import AgentRuntime
    from iron_jarvis.agents.types import get_agent_definition
    from iron_jarvis.core.models import AgentType
    from iron_jarvis.providers.adapters.mock import MockLLMAdapter

    s = await _seed(tmp_path)
    p = s.p

    class _Capture(MockLLMAdapter):
        name = "daywall"
        model = "daywall-1"

        def __init__(self, script):
            super().__init__(script)
            self.seen: list = []

        async def complete(self, *, system, messages, tools):  # type: ignore[override]
            self.seen.append(list(messages))
            return self._script.pop(0)

    adapter = _Capture([
        LLMResponse(tool_calls=[ToolCall("c1", "changes_list", {"story": True})], finish_reason="tool_use"),
        LLMResponse(text="done", finish_reason="stop"),
    ])
    p.providers.register("daywall", lambda: adapter)
    base = get_agent_definition(AgentType.BUILDER)
    definition = replace(base, tools=[*base.tools, "changes_list"])
    session = await Orchestrator(p).create_session(
        "What did you do today?", AgentType.BUILDER, provider="daywall", workspace_root=str(s.lark),
    )
    await AgentRuntime(p).run(session, definition)
    tool_msgs = [m for m in adapter.seen[-1] if getattr(m, "role", "") == "tool"]
    assert tool_msgs, "the run never asked for its day"
    content = str(tool_msgs[-1].content)
    assert "“Hedge plan”" in content, content[:1500]
    for name in ALL_MOSSGIEL:
        assert name not in content, (name, content[:1500])
    assert "from other clients' work were left out of this client's chat." in content, content


def test_the_handbook_says_the_day_keeps_the_wall():
    """The Handbook's day section says a chat for one client is not told
    another client's work, and the rules entry names this file."""
    root = Path(RS.__file__).resolve().parents[3]
    rules = (root / "docs" / "rules" / "tools.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "test_h34_day_wall.py" in rules
    book = " ".join((root / "docs" / "HANDBOOK.md").read_text(encoding="utf-8").split())
    assert "keeps the wall between your clients" in book
    assert "never whose" in book and "Your own page keeps every name." in book
    # H-34 review 4: the ordinary chat (no client's) is said too, and the
    # closing sentence never says nothing changes for it.
    assert "**An ordinary chat keeps the wall too.** In a chat that belongs to no client" in book
    assert "a client's work is told only when your own message names that client" in book
    assert "nothing changes unless you ask about your day in a client's chat" not in book
    # H-34 part B: the bullet H-31 narrowed says again that a late answer is checked.
    assert "held back when they read like an order, whenever they arrive" in book
    assert "Two answers are not checked or held back" not in book
