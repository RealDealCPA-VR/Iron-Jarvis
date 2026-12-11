"""Next leaps 15-c (master plan R5.8): the same "From memory" line on agent
runs and coding sessions (``docs/next-leaps/04-a-memory-that-compounds.md``,
idea 15, "See what it remembered, and correct it").

A chat reply has carried ``used`` since 15-a: what Iron Jarvis was GIVEN from
memory for it, recorded where each grounding hop built its text. Now:

* an AGENT RUN opens a collector around each of its own grounding hops (the
  lessons, the client block, the work block, the project's knowledge, the
  memory fabric), keeps the list on its row (``Session.used_json``) and
  serves it on its page (``GET /sessions/{id}``) and on its card (the
  receipt read, ``GET /sessions/{id}/result``, and the card the daemon
  delivers into the chat); ``shaped`` is measured on the run's RESULT;
* a hop whose text was left out adds nothing, a collector closed by its
  caller takes nothing more, and the prompt is byte for byte the same;
* a task from another computer keeps and serves nothing; a run that keeps
  its words on this PC shows the list on a card only where its own chat is
  Local only now (the rule of the "Checked" line);
* That's wrong on a run's item goes through the one door with the run's
  ``session_id`` and is checked against THAT run's own list;
* a CODING SESSION's reply line keeps the chat lane's ``used`` (``LINE_KEYS``
  and ``_ReplyWatch.lines``), so it survives a reload;
* on the PHONE, "what did you use?" is answered by ``memory_used`` in plain
  lines: no ids, no recap lines, no paths.

Made-up names and folders only.
"""

from __future__ import annotations

import asyncio
import json
import threading
from contextvars import copy_context
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import AgentType, ChatThreadRecord, Session
from iron_jarvis.memory import used as U
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap.models import RECAP_KEPT, WorkRecap

EUROS = "DECIDED: this project reports prices in euros"
PREF = "Always give prices with the currency symbol first"


# --------------------------------------------------------------------------- #
# the world: the real app, a record, a model that only listens
# --------------------------------------------------------------------------- #
def _make_world(root, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(root / "home"))
    p = app.state.platform
    s = SimpleNamespace(app=app, client=TestClient(app), p=p, engine=p.engine, tmp=root,
                        systems=[], answer=None)
    for name in ("Price lists", "Elsewhere"):
        (root / name).mkdir(parents=True)
    s.prices, s.elsewhere = root / "Price lists", root / "Elsewhere"

    real_get = p.providers.get

    def spy_get(provider, model=None):
        adapter = real_get(provider, model)
        real_complete = adapter.complete

        async def spy(*, system, messages, tools, **kw):
            s.systems.append(system)
            resp = await real_complete(system=system, messages=messages, tools=tools, **kw)
            if s.answer is not None:
                resp.text = s.answer
            return resp

        adapter.complete = spy
        return adapter

    monkeypatch.setattr(p.providers, "get", spy_get)
    return s


@pytest.fixture()
def world(tmp_path, monkeypatch):
    U.forget_turns()
    yield _make_world(tmp_path, monkeypatch)
    U.forget_turns()


def _chat(engine, title, folder, *, hours_ago=1.0, local_only=False) -> str:
    setup: dict = {"workspace_dir": str(folder)} if folder else {}
    if local_only:
        setup["local_only"] = True
    messages = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]
    with session_scope(engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages),
                               setup_json=json.dumps(setup) if setup else "",
                               updated_at=utcnow() - timedelta(hours=hours_ago))
        db.add(rec)
        db.commit()
        return rec.id


def _recap(engine, tid, text):
    with session_scope(engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT, text=text,
                         source_updated=R.stamp_of(rec.updated_at)))
        db.commit()


def _row(engine, sid) -> Session:
    with session_scope(engine) as db:
        row = db.get(Session, sid)
        db.expunge(row)
    return row


async def _run(world, task, folder=None, *, origin=None, options=None, runtime=None):
    """One real agent run (the demo model answers at once); its row."""
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.runtime import AgentRuntime
    from iron_jarvis.agents.types import get_agent_definition

    world.systems.clear()
    session = await Orchestrator(world.p).create_session(
        task, AgentType.BUILDER, workspace_root=str(folder) if folder else None,
        origin=origin, options=options,
    )
    rt = runtime or AgentRuntime(world.p)
    await rt.run(session, get_agent_definition(AgentType.BUILDER))
    assert world.systems, "the run never asked its model"
    return _row(world.engine, session.id)


def _priced_folder(world) -> str:
    tid = _chat(world.engine, "Monday price list", world.prices, hours_ago=48)
    _recap(world.engine, tid, f"DONE: priced the spring list\n{EUROS}")
    _chat(world.engine, "Somewhere else entirely", world.elsewhere, hours_ago=1)
    return tid


# --------------------------------------------------------------------------- #
# 1. an agent run keeps what memory gave it, on its row, its page and its card
# --------------------------------------------------------------------------- #
async def test_a_finished_run_keeps_the_work_record_lines_it_was_given_on_its_page_and_card(world):
    from iron_jarvis.agents.runtime import run_used

    tid = _priced_folder(world)
    row = await _run(world, "update the price list for Wednesday", world.prices)
    used, more = run_used(row)
    recap = [i for i in used if i["kind"] == "recap"]
    assert len(recap) == 1, used
    assert recap[0]["id"] == f"chat:{tid}" and recap[0]["label"] == "Monday price list"
    assert EUROS.split(": ", 1)[1] in " ".join(recap[0]["lines"])
    assert recap[0]["fix"] == ["correct", "forget"]
    assert more == 0
    assert not any("Somewhere else" in i["label"] for i in used), "another folder's work was not told"
    assert not any(i["id"] == row.id for i in used), "the run itself is never its own memory"
    # The list never says more than the prompt: the recap item is the block's.
    assert B.HEAD in world.systems[0] and "Monday price list" in world.systems[0]

    page = world.client.get(f"/sessions/{row.id}").json()["session"]
    card = world.client.get(f"/sessions/{row.id}/result").json()
    for got in (page, card):
        assert [i["id"] for i in got["used"]] == [i["id"] for i in used]
        assert got["used_more"] == 0


async def test_a_kept_preference_told_to_a_run_is_listed_with_its_fixes(world, monkeypatch):
    from iron_jarvis.agents.runtime import run_used

    # The fabric may recall the same preference; with it saying nothing, only
    # the lessons hop can list it (so this pins that hop's own collector).
    monkeypatch.setattr(world.p.fabric, "ground", lambda *a, **k: "")
    pref = world.p.learning.note_preference(PREF)
    row = await _run(world, "write the spring price list", world.elsewhere)
    assert PREF in world.systems[0]
    used, _more = run_used(row)
    item = next(i for i in used if i["kind"] == "preference")
    assert item["id"] == pref.id and item["label"] == PREF and item["fix"] == ["correct", "forget"]


async def test_a_clients_preference_told_to_a_run_in_its_folder_is_listed_with_its_client(world):
    from iron_jarvis.agents.runtime import run_used
    from iron_jarvis.workmap.clients import store as client_store

    folder = world.tmp / "Clients" / "Hartleys"
    folder.mkdir(parents=True)
    cid = client_store.create(world.p, folder=str(folder), name="Hartleys")["client"]["id"]
    kept = client_store.keep_preference(world.p, cid, "Send the invoices on Fridays.", origin="typed")
    row = await _run(world, "send this week's invoices", folder)
    assert "Send the invoices on Fridays." in world.systems[0]
    cps = [i for i in run_used(row)[0] if i["kind"] == "client_preference"]
    assert [c["id"] for c in cps] == [kept["preference"]["id"]]
    assert cps[0]["client"] == cid and cps[0]["fix"] == ["correct", "forget"]


async def test_what_the_memory_fabric_told_a_run_is_listed_by_its_own_row(world):
    from iron_jarvis.agents.runtime import run_used

    layers = world.p.memory
    layers.write("user", "office", "The office address is 1 Old Road")
    entry = layers.find("user", "office")
    row = await _run(world, "what is the office address", world.elsewhere)
    assert "1 Old Road" in world.systems[0]
    mem = [i for i in run_used(row)[0] if i["kind"] == "memory"]
    assert [i["id"] for i in mem] == [entry.id] and mem[0]["fix"] == ["correct", "forget"]


async def test_a_projects_knowledge_told_to_a_run_is_listed(world, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.runtime import AgentRuntime, run_used
    from iron_jarvis.agents.types import get_agent_definition
    from iron_jarvis.core.models import Project
    from iron_jarvis.projects.knowledge import add_knowledge

    with session_scope(world.engine) as db:
        proj = Project(name="Spring catalogue", root=str(world.elsewhere))
        db.add(proj)
        db.commit()
        pid = proj.id
    know = add_knowledge(world.p, pid, "Catalogue style", "Every price ends in .99 in the catalogue.")
    # The fabric may recall the same knowledge; with it saying nothing, only
    # the project hop can list it.
    monkeypatch.setattr(world.p.fabric, "ground", lambda *a, **k: "")
    world.systems.clear()
    session = await Orchestrator(world.p).create_session(
        "price the catalogue", AgentType.BUILDER, workspace_root=str(world.elsewhere), project_id=pid,
    )
    await AgentRuntime(world.p).run(session, get_agent_definition(AgentType.BUILDER))
    assert "ends in .99" in world.systems[0]
    items = [i for i in run_used(_row(world.engine, session.id))[0] if i["kind"] == "project"]
    assert [i["id"] for i in items] == [know.id] and items[0]["fix"] == ["correct", "exclude"]


async def test_shaped_is_measured_on_the_runs_result_never_on_its_task(world):
    from iron_jarvis.agents.runtime import run_used

    world.p.learning.note_preference(PREF)
    world.answer = "Done: the list now puts the currency symbol first."
    row = await _run(world, "write the spring price list", world.elsewhere)
    item = next(i for i in run_used(row)[0] if i["kind"] == "preference")
    assert item["shaped"] is True, "the result carries the preference's own words"
    world.answer = "Done."
    row = await _run(world, "write the spring price list", world.elsewhere)
    item = next(i for i in run_used(row)[0] if i["kind"] == "preference")
    assert item["shaped"] is False


async def test_recording_never_changes_the_prompt_byte_for_byte(tmp_path, monkeypatch):
    """Recording only looks: the same run in the same record, once with the
    collectors working and once with them made inert (two homes, so the
    second run is not told the first), sends the very same prompt (ids and
    the two homes' paths aside), and the inert one writes nothing."""
    import iron_jarvis.agents.runtime as RT

    class _Inert:
        def __enter__(self):
            return U.Told()

        def __exit__(self, *exc):
            return False

    got = []
    for inert in (False, True):
        w = _make_world(tmp_path / ("b" if inert else "a"), monkeypatch)
        pref = w.p.learning.note_preference(PREF)
        tid = _priced_folder(w)
        if inert:
            monkeypatch.setattr(RT._used, "collect", lambda: _Inert())
        row = await _run(w, "update the price list", w.prices)
        system = w.systems[0]
        from sqlmodel import select

        from iron_jarvis.core.models import AgentRun

        with session_scope(w.engine) as db:
            for r in db.exec(select(AgentRun).where(AgentRun.session_id == row.id)):
                system = system.replace(r.id, "<run>")
        for own, said in ((row.id, "<session>"), (str(w.tmp), "<root>"), (pref.id, "<pref>"), (tid, "<chat>")):
            system = system.replace(own, said)
        got.append((system, row))
    (with_lists, row_a), (without, row_b) = got
    assert RT.run_used(row_a)[0], "this run WAS given something"
    assert B.HEAD in with_lists and PREF in with_lists
    assert with_lists == without
    assert str(getattr(row_b, "used_json", "") or "") == "", "nothing collected: nothing written"


async def test_a_run_on_a_row_an_earlier_run_filled_clears_it_when_it_is_given_nothing(world, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.runtime import AgentRuntime, run_used
    from iron_jarvis.agents.types import get_agent_definition

    session = await Orchestrator(world.p).create_session("tidy up", AgentType.BUILDER,
                                                        workspace_root=str(world.elsewhere))
    stale = U.run_record([U.finish([U.make("chat", "chat-x", "An old chat", fix=U.EXCLUDE_FIXES)])[0]])
    with session_scope(world.engine) as db:
        row = db.get(Session, session.id)
        row.used_json = stale
        db.add(row)
        db.commit()
    session.used_json = stale
    await AgentRuntime(world.p).run(session, get_agent_definition(AgentType.BUILDER))
    assert run_used(_row(world.engine, session.id)) == ([], 0)


# --------------------------------------------------------------------------- #
# 2. a hop whose text was left out adds nothing; a closed collector takes nothing
# --------------------------------------------------------------------------- #
async def test_a_work_hop_that_failed_after_noting_adds_nothing_to_the_list(world, monkeypatch):
    from iron_jarvis.agents.runtime import run_used

    def noting_then_failing(platform, **kw):
        U.note("work", "chat:ghost", "Work the prompt never carried", fix=U.EXCLUDE_FIXES)
        raise RuntimeError("the record could not be read")

    monkeypatch.setattr(B, "work_block", noting_then_failing)
    world.p.learning.note_preference(PREF)
    row = await _run(world, "update the price list", world.prices)
    used, _more = run_used(row)
    assert not any(i["id"] == "chat:ghost" for i in used), used
    assert any(i["kind"] == "preference" for i in used), "the hops that were told still are"


def test_a_closed_collector_takes_nothing_from_a_thread_its_caller_stopped_waiting_for():
    go, noted = threading.Event(), threading.Event()

    def late_hop():
        go.wait(5)
        U.note("work", "chat:late", "Told after the wait was over")
        noted.set()

    with U.collect() as sink:
        ctx = copy_context()  # what asyncio.to_thread hands the hop's thread
        t = threading.Thread(target=ctx.run, args=(late_hop,))
        t.start()
    go.set()
    assert noted.wait(5)
    t.join(5)
    assert list(sink) == [] and sink.closed
    assert not U.collecting(), "the collector is reset on the way out"


def test_the_runs_record_reads_back_only_well_formed_items():
    item = U.finish([U.make("work", "chat:a", "Spring prices", fix=U.EXCLUDE_FIXES)])[0]
    assert U.run_record([]) == ""
    raw = U.run_record([item, {"kind": "secret", "id": "x", "label": "y"}], more=3)
    used, more = U.run_list(raw)
    assert [i["id"] for i in used] == ["chat:a"] and more == 3
    for junk in ("", None, "not json", "[]", '{"used": "x"}', '{"used": [], "more": 4}'):
        assert U.run_list(junk) == ([], 0), junk
    many = U.run_record([dict(item, id=f"chat:{n}") for n in range(40)])
    assert len(U.run_list(many)[0]) == U.MAX_ITEMS


# --------------------------------------------------------------------------- #
# 3. what may not leave: another computer's task, and a run's words kept home
# --------------------------------------------------------------------------- #
async def test_a_task_from_another_computer_keeps_and_serves_nothing(world):
    from iron_jarvis.agents.runtime import run_used

    world.p.learning.note_preference(PREF)
    _priced_folder(world)
    row = await _run(world, "update the price list", world.prices, origin="remote:desk")
    assert str(row.used_json or "") == ""
    # Even a row that somehow holds a list serves none of it.
    item = U.finish([U.make("chat", "chat-x", "An old chat", fix=U.EXCLUDE_FIXES)])[0]
    with session_scope(world.engine) as db:
        r = db.get(Session, row.id)
        r.used_json = U.run_record([item])
        db.add(r)
        db.commit()
    assert run_used(_row(world.engine, row.id)) == ([], 0)
    assert world.client.get(f"/sessions/{row.id}").json()["session"]["used"] == []
    assert world.client.get(f"/sessions/{row.id}/result").json()["used"] == []


def _home_run(world, *, chat_local_only: bool) -> tuple[str, str]:
    """A Local only run asked in a chat, holding a list on its row."""
    tid = _chat(world.engine, "Asking chat", world.elsewhere, local_only=chat_local_only)
    item = U.finish([U.make("chat", "chat-x", "An old chat", fix=U.EXCLUDE_FIXES)])[0]
    with session_scope(world.engine) as db:
        row = Session(task="tidy up", agent_type=AgentType.BUILDER, workspace_path=str(world.elsewhere),
                      options_json=json.dumps({"local_only": True, "chat_thread_id": tid}),
                      used_json=U.run_record([item]))
        db.add(row)
        db.commit()
        return row.id, tid


def test_a_run_that_keeps_its_words_home_shows_its_list_on_a_card_only_in_a_local_only_chat(world):
    from iron_jarvis.agents.chat_delivery import delivery_result, deliver_session_line

    sid, tid = _home_run(world, chat_local_only=False)
    card = world.client.get(f"/sessions/{sid}/result").json()
    assert "used" not in card and "used_more" not in card
    # The run's own page is the owner's screen: it still says it.
    assert [i["id"] for i in world.client.get(f"/sessions/{sid}").json()["session"]["used"]] == ["chat-x"]
    assert [i["id"] for i in delivery_result(world.engine, sid)["used"]] == ["chat-x"]
    deliver_session_line(world.engine, _row(world.engine, sid))
    with session_scope(world.engine) as db:
        lines = json.loads(db.get(ChatThreadRecord, tid).messages_json)
    delivered = [m for m in lines if isinstance(m.get("receipt"), dict)]
    assert delivered and "used" not in delivered[-1]["receipt"], delivered[-1:]

    sid2, tid2 = _home_run(world, chat_local_only=True)
    card2 = world.client.get(f"/sessions/{sid2}/result").json()
    assert [i["id"] for i in card2["used"]] == ["chat-x"]
    deliver_session_line(world.engine, _row(world.engine, sid2))
    with session_scope(world.engine) as db:
        lines2 = json.loads(db.get(ChatThreadRecord, tid2).messages_json)
    delivered2 = [m for m in lines2 if isinstance(m.get("receipt"), dict)]
    assert [i["id"] for i in delivered2[-1]["receipt"]["used"]] == ["chat-x"]


async def test_a_run_that_keeps_its_words_home_gives_its_list_to_chat_only_in_a_local_only_chat(world):
    """The chat door to a run's list (memory_used, memory_fix, through
    ``memory/fix.last_source``) keeps the card's rule: a run that keeps its
    words on this PC is passed over in a chat that is not Local only."""
    from iron_jarvis.agents.chat_delivery import deliver_session_line
    from iron_jarvis.memory import fix as F
    from iron_jarvis.settings import records_memory as RM

    used = world.p.registry.get("memory_used")
    fix = world.p.registry.get("memory_fix")

    async def passed_over(chat: str) -> None:
        assert F.last_source(world.p, chat) is None
        out = await used.execute({}, _tool_ctx(world.p, chat))
        assert out.output == RM.NOTHING and out.data["items"] == [], out.output
        assert "An old chat" not in out.output and "chat-x" not in out.output
        refused = await fix.execute({"item": "chat:chat-x", "action": "exclude"}, _tool_ctx(world.p, chat))
        assert not refused.ok and refused.error.startswith(RM.NOTHING), refused.error

    sid, tid = _home_run(world, chat_local_only=False)
    deliver_session_line(world.engine, _row(world.engine, sid))
    # The chat's saved line (after a restart: this process kept nothing).
    assert U.chat_order(tid) == []
    await passed_over(tid)
    # The order this process kept (``used.chat_order``), the path a live
    # daemon takes first when the run is given something.
    U.remember_run(tid, sid)
    assert U.chat_order(tid) == [("run", sid, [])]
    await passed_over(tid)
    # The fix route from the run's own page (the owner's screen) still reaches it.
    assert [i["id"] for i in F.run_items(world.p, sid)] == ["chat-x"]

    sid2, tid2 = _home_run(world, chat_local_only=True)
    deliver_session_line(world.engine, _row(world.engine, sid2))
    assert F.last_source(world.p, tid2)[:2] == (F.SOURCE_RUN, sid2)
    U.remember_run(tid2, sid2)
    assert F.last_source(world.p, tid2)[:2] == (F.SOURCE_RUN, sid2)
    out2 = await used.execute({}, _tool_ctx(world.p, tid2))
    assert out2.output.startswith(RM.RUN_LEAD) and "[chat:chat-x]" in out2.output, out2.output

    # Named from ANOTHER chat that is not Local only: passed over there too.
    other = _chat(world.engine, "Another chat", world.elsewhere, local_only=False)
    _thread_lines(world.engine, other, [{"role": "assistant", "content": "Handed over.", "fromSession": sid2}])
    assert F.last_source(world.p, other) is None
    out3 = await used.execute({}, _tool_ctx(world.p, other))
    assert "An old chat" not in out3.output, out3.output

    done = await fix.execute({"item": "chat:chat-x", "action": "exclude"}, _tool_ctx(world.p, tid2))
    assert done.ok, done.error


# --------------------------------------------------------------------------- #
# 4. That's wrong on a run's item: the one door, against THAT run's list
# --------------------------------------------------------------------------- #
async def test_thats_wrong_on_a_runs_item_is_checked_against_that_runs_own_list(world):
    from iron_jarvis.memory import excluded as X

    tid = _priced_folder(world)
    row = await _run(world, "update the price list", world.prices)
    page = world.client.get(f"/sessions/{row.id}").json()["session"]
    recap = next(i for i in page["used"] if i["kind"] == "recap")
    wrong = {"session_id": row.id, "kind": "chat", "item_id": "chat-never-given", "action": "exclude"}
    r = world.client.post("/memory/used/fix", json=wrong)
    assert r.status_code == 404 and "this run was given" in r.json()["detail"]
    gone = world.client.post("/memory/used/fix", json={**wrong, "session_id": "sess_nope"})
    assert gone.status_code == 404 and "That run is no longer on record" in gone.json()["detail"]
    # A turn id alone never reaches a run's list.
    assert world.client.post("/memory/used/fix", json={
        "turn_id": row.id, "kind": "recap", "item_id": recap["id"], "action": "forget",
    }).status_code == 404
    line = next(x for x in recap["lines"] if "euros" in x)
    r = world.client.post("/memory/used/fix", json={
        "session_id": row.id, "kind": "recap", "item_id": recap["id"], "action": "forget", "line": line,
    })
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "withdrawn" and r.json()["action_id"]
    with session_scope(world.engine) as db:
        kept = db.get(WorkRecap, f"chat:{tid}")
        assert "euros" not in kept.text and "priced the spring list" in kept.text
    assert X.refs(world.engine) == {}


# --------------------------------------------------------------------------- #
# 5. a coding session's reply keeps the chat lane's list
# --------------------------------------------------------------------------- #
def test_a_coding_replys_line_keeps_what_it_was_given_from_memory():
    from iron_jarvis.daemon.routes import build as BR
    from iron_jarvis.harness import sessions as S

    item = {"kind": "preference", "id": "p1", "label": PREF, "when": "", "href": "", "fix": [],
            "shaped": True}
    w = BR._ReplyWatch()
    w.done = {"reply": "Done.", "used": [item, "junk"], "used_more": 3}
    line = [x for x in w.lines("bt_1", "done") if x["role"] == "assistant"][0]
    assert line["used"] == [item] and line["usedMore"] == 3
    for key in ("used", "usedMore"):
        assert key in S.LINE_KEYS, key
    assert S._clean_line(line, "now")["used"] == [item]
    w2 = BR._ReplyWatch()
    w2.done = {"reply": "Done.", "used": [], "used_more": 0}
    bare = [x for x in w2.lines("bt_2", "done") if x["role"] == "assistant"][0]
    assert "used" not in bare and "usedMore" not in bare, "nothing from memory: the line is as before"


def test_a_fix_from_a_coding_reply_reads_its_saved_line_after_a_restart(world):
    """The process's turn list is lost on restart; the coding session's own
    saved line (a ChatThreadRecord) still names what the reply was given."""
    from iron_jarvis.harness import sessions as S

    pref = world.p.learning.note_preference("Always give prices in dollars")
    item = U.finish([U.make("preference", pref.id, pref.text, fix=U.CHANGE_FIXES)])[0]
    row = S.create(world.engine, str(world.elsewhere), "Coding session")
    S.append_lines(world.engine, row.id, [
        {"role": "user", "content": "go", "turnId": "bt_9"},
        {"role": "assistant", "content": "Done.", "turnId": "bt_9", "used": [item]},
    ])
    U.forget_turns()
    r = world.client.post("/memory/used/fix", json={
        "turn_id": "bt_9", "thread_id": row.id, "kind": "preference", "item_id": pref.id,
        "action": "correct", "text": "Always give prices in euros",
    })
    assert r.status_code == 200, r.text
    from iron_jarvis.learning.models import LessonRecord

    with session_scope(world.engine) as db:
        prefs = sorted(r.text for r in db.query(LessonRecord).all() if r.source == "preference")
    assert prefs == ["Always give prices in euros"]


# --------------------------------------------------------------------------- #
# 6. on the phone, "what did you use?" is plain lines
# --------------------------------------------------------------------------- #
def _tool_ctx(platform, thread: str):
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(workspace=Path(platform.config.home), session_id="chat", agent_run_id="",
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
                       thread_id=thread)


def test_on_the_phone_memory_used_answers_in_plain_lines(world):
    from iron_jarvis.providers import failure_words as FW

    recap = U.finish([U.make("recap", "chat:c1", r"Tidy C:\Sites\shop\old images", fix=U.CHANGE_FIXES,
                             lines=["DONE: removed 40 old images"])])[0]
    pref = U.finish([U.make("preference", "p1", PREF, fix=U.CHANGE_FIXES)])[0]
    U.remember_turn("t1", "chat-phone", [recap, pref])
    tool = world.p.registry.get("memory_used")

    desk = asyncio.run(tool.execute({}, _tool_ctx(world.p, "chat-phone")))
    assert "[recap:chat:c1]" in desk.output and "line: DONE: removed 40 old images" in desk.output

    with FW.phone_surface():
        phone = asyncio.run(tool.execute({}, _tool_ctx(world.p, "chat-phone")))
    out = phone.output
    assert "- Recap of earlier work: Tidy old images" in out
    assert f"- Your preference: {PREF}" in out
    assert "[" not in out.split("\n", 1)[1], "no ids on the phone"
    assert "line:" not in out and "removed 40 old images" not in out, "no recap lines on the phone"
    assert "Sites" not in out and "C:" not in out, "no paths on the phone"
    assert phone.data["items"] == [
        {"kind": "recap", "line": "- Recap of earlier work: Tidy old images"},
        {"kind": "preference", "line": f"- Your preference: {PREF}"},
    ]


# --------------------------------------------------------------------------- #
# 7. chat reaches a run's list: memory_used and memory_fix, desk and phone
# --------------------------------------------------------------------------- #
OLDER = "An older chat about invoices"


def _older_reply(world, chat: str) -> dict:
    """An earlier reply in ``chat`` that was given an earlier chat (a kind
    no run here is told)."""
    item = U.finish([U.make("chat", "chat-older", OLDER, fix=U.EXCLUDE_FIXES)])[0]
    U.remember_turn("t-older", chat, [item])
    return item


def _thread_lines(engine, tid: str, lines: list) -> None:
    with session_scope(engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        rec.messages_json = json.dumps(json.loads(rec.messages_json or "[]") + lines)
        db.add(rec)
        db.commit()


async def test_what_did_you_use_after_a_hand_off_answers_from_the_run_and_fixes_its_item(world):
    from iron_jarvis.memory import fix as F
    from iron_jarvis.settings import records_memory as RM

    tid = _priced_folder(world)
    chat = _chat(world.engine, "Hand it over", None)
    older = _older_reply(world, chat)
    row = await _run(world, "update the price list", world.prices, options={"chat_thread_id": chat})
    run_items = F.run_items(world.p, row.id)
    assert any(i["kind"] == "recap" for i in run_items)
    assert F.last_source(world.p, chat)[:2] == (F.SOURCE_RUN, row.id)

    used = world.p.registry.get("memory_used")
    out = await used.execute({}, _tool_ctx(world.p, chat))
    assert out.output.startswith(RM.RUN_LEAD)
    assert "Recap of earlier work" in out.output and OLDER not in out.output, "the run's list, not the older reply's"
    assert out.data["session_id"] == row.id and "turn" not in out.data
    assert {i["id"] for i in out.data["items"]} == {i["id"] for i in run_items}

    fix = world.p.registry.get("memory_fix")
    wrong = await fix.execute({"item": f"chat:{older['id']}", "action": "exclude"}, _tool_ctx(world.p, chat))
    assert not wrong.ok and wrong.error == F.NOT_IN_RUN, "the older reply's item is not this run's"
    recap = next(i for i in run_items if i["kind"] == "recap")
    line = next(x for x in recap["lines"] if "euros" in x)
    done = await fix.execute({"item": f"recap:{recap['id']}", "action": "forget", "line": line},
                             _tool_ctx(world.p, chat))
    assert done.ok, done.error
    with session_scope(world.engine) as db:
        kept = db.get(WorkRecap, f"chat:{tid}")
        assert "euros" not in kept.text and "priced the spring list" in kept.text

    # A newer reply given something is the newest thing again.
    newer = U.finish([U.make("chat", "chat-z", "A newer chat", fix=U.EXCLUDE_FIXES)])[0]
    U.remember_turn("t-newer", chat, [newer])
    assert F.last_source(world.p, chat) == (F.SOURCE_REPLY, "t-newer", [newer])


async def test_on_the_phone_a_hand_off_is_answered_from_the_run_in_plain_lines(world):
    from iron_jarvis.providers import failure_words as FW
    from iron_jarvis.settings import records_memory as RM

    _priced_folder(world)
    chat = _chat(world.engine, "Hand it over", None)
    _older_reply(world, chat)
    row = await _run(world, "update the price list", world.prices, options={"chat_thread_id": chat})
    used = world.p.registry.get("memory_used")
    with FW.phone_surface():
        phone = await used.execute({}, _tool_ctx(world.p, chat))
    out = phone.output
    assert out.startswith(RM.PHONE_RUN_LEAD), out
    assert "- Recap of earlier work: Monday price list" in out
    assert OLDER not in out
    assert "[" not in out.split("\n", 1)[1] and "line:" not in out and row.id not in out
    assert phone.data["run"] is True


async def test_after_a_restart_the_chats_saved_lines_say_whether_the_run_is_newest(world):
    from iron_jarvis.memory import fix as F

    _priced_folder(world)
    chat = _chat(world.engine, "Hand it over", None)
    item = U.finish([U.make("chat", "chat-older", OLDER, fix=U.EXCLUDE_FIXES)])[0]
    row = await _run(world, "update the price list", world.prices, options={"chat_thread_id": chat})
    U.forget_turns()  # a restart: only what the chat saved is left
    _thread_lines(world.engine, chat, [
        {"role": "assistant", "content": "Prices.", "turnId": "t-old", "used": [item]},
        {"role": "assistant", "content": "Updated.", "sessionId": row.id, "receipt": {"found": True}},
    ])
    got = F.last_source(world.p, chat)
    assert got[:2] == (F.SOURCE_RUN, row.id) and got[2] == F.run_items(world.p, row.id)
    _thread_lines(world.engine, chat, [{"role": "assistant", "content": "Euros.", "turnId": "t-new", "used": [item]}])
    assert F.last_source(world.p, chat) == (F.SOURCE_REPLY, "t-new", [item])


async def test_a_run_given_nothing_or_from_another_computer_is_passed_over(world):
    from iron_jarvis.memory import fix as F

    chat = _chat(world.engine, "Hand it over", None)
    older = _older_reply(world, chat)
    U.remember_run(chat, "sess_never_on_record")
    row = await _run(world, "say hello", None, options={"chat_thread_id": chat})
    U.remember_run(chat, row.id)
    assert F.run_items(world.p, row.id) == []
    assert F.last_source(world.p, chat) == (F.SOURCE_REPLY, "t-older", [older])
    # A task from another computer serves nothing, even with a list on its row.
    remote = await _run(world, "update the price list", world.prices, origin="remote:desk",
                        options={"chat_thread_id": chat})
    with session_scope(world.engine) as db:
        r = db.get(Session, remote.id)
        r.used_json = U.run_record([older])
        db.add(r)
        db.commit()
    U.remember_run(chat, remote.id)
    assert F.run_items(world.p, remote.id) == []
    assert F.last_source(world.p, chat) == (F.SOURCE_REPLY, "t-older", [older])
    # A run's mark keeps the place it took first: a later note never moves it.
    U.remember_turn("t-mid", chat, [older])
    U.remember_run(chat, "sess_never_on_record")
    assert [k for k, _r, _i in U.chat_order(chat)][:2] == ["turn", "run"]
