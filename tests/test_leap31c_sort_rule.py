"""Idea 31-c: a watched folder can sort itself.

A FILE rule whose own words sort what arrives ("Sort each new file into its
folder") holds the two sorting tools in its own run, plans ONLY the files
whose arrival started it, and carries out exactly the plan it made, with
nobody there:

* the whole path, end to end: the rule fires on a new statement, its run
  plans it into the folder the last one went to and moves it there (the
  user's yes was the rule's kept OK); the rule's own move never starts it
  again, a file the user drops in its place does; a file any Undo puts back
  (of its own sort, a sort made in a chat, a rename, a download moved, Iron
  Jarvis's own patch: every kind of Undo is read or named as leaving no
  file) does not start it either, nor does a file Iron Jarvis moved or
  renamed inside the watched folder (a file moved in from outside does);
* a start with ``per_file`` off names every one of its files whole, so each
  is among its run's arrivals;
* a sorting rule's Rehearse pressed before any file arrived, or once every
  file its sample names is gone from where it arrived, says so and runs
  nothing;
* only a rule's OWN run (read from the run's row) skips "the user has not
  seen the plan": a chat still is refused; a rule's run is refused a move
  with no plan, a plan it did not make, a move its plan does not hold, and
  any file whose arrival did not start it (read from the run's row, written
  by the rule's door);
* a sorting rule moves a PDF whole, given by its own path too: no page of
  it is read and no scan plan is made in a rule's run;
* its moves are read by the rule's Limits (a move outside them stops the
  run), and its rehearsal counts them ("move 2 groups of files");
* no other run holds the sorting tools, and a file's or folder's name never
  decides it: the rule's own words do.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.agents.runtime import SORT_RULE_TOOLS, sort_rule_tools
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.documents import files_move as FM
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.reflex import limits as L
from iron_jarvis.reflex import router as reflex_router
from iron_jarvis.reflex.router import file_context
from iron_jarvis.tools import rehearsal as R
from iron_jarvis.tools.autoselect import wants_sort_arrivals
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.triggers import starts

from .test_leap31c_learned_folder import SortPlanner, _write

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

SORT_TASK = "Sort each new file into its folder: {path}"


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    p = app.state.platform
    ws = tmp_path / "Intake"
    ws.mkdir()
    planner = SortPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    yield app, p, client, ws, planner
    client.close()


def _chat_ctx(p, ws: Path, turn_id: str) -> ToolContext:
    from iron_jarvis.documents.sources import SourceTurn

    return ToolContext(
        workspace=ws, session_id="chat", agent_run_id="chat", config=p.config, event_bus=p.event_bus,
        engine=p.engine, thread_id="thr_sort",
        source_turn=SourceTurn(thread_id="thr_sort", turn_id=turn_id, engine=p.engine),
    )


def _run_row(p, ws: Path, *, arrived=(), rule_id: str = "rule_sorter", source: str = "file", task: str = "Sort it",
             origin: str = "") -> str:
    """A rule's run as its door writes it: the rule, its source, the files
    whose arrival started it, and that its own words sort what arrives."""
    options = {"rule_id": rule_id, "rule_source": source}
    if rule_id and source == "file":
        options.update({"rule_files": [str(a) for a in arrived], "rule_sorts": True})
    with session_scope(p.engine) as db:
        row = SessionRow(task=task, workspace_path=str(ws), origin=origin, options_json=json.dumps(options))
        db.add(row)
        db.commit()
        return row.id


def _run_ctx(p, ws: Path, sid: str) -> ToolContext:
    """A run's call as the agent runtime makes it: the run is its own turn."""
    from iron_jarvis.documents.sources import SourceTurn

    return ToolContext(workspace=ws, session_id=sid, agent_run_id=sid, config=p.config, event_bus=p.event_bus,
                       engine=p.engine, source_turn=SourceTurn(turn_id=sid))


def _invoke(p, name: str, args: dict, ctx: ToolContext):
    return asyncio.run(p.registry.invoke(name, args, ctx, p.permissions, None,
                                         session_allow={name}, allowed_names={name}))


def _call_of(output: str) -> dict:
    line = next(x for x in output.splitlines() if x.startswith('{"plan_id"'))
    return json.loads(line)


def _first_sort(p, client, ws: Path) -> None:
    _write(ws, "nw_jan.txt")
    card = _invoke(p, "stack_plan", {"path": str(ws)}, _chat_ctx(p, ws, "turn-1")).data["stack_plan"]
    res = client.post(f"/documents/stack/{card['plan_id']}/move",
                      json={"rows": [{"from": "nw_jan.txt", "to": "Money/Northwind/nw_jan.txt"}]})
    assert res.status_code == 200, res.text


# --------------------------------------------------------------------------- #
# end to end: the rule fires, its run plans and moves
# --------------------------------------------------------------------------- #
def _scripted(arrived: Path, seen: list):
    state = {"n": 0}

    async def fake_stream(*, system=None, messages=None, tools=None, **kw):
        i = state["n"]
        state["n"] += 1
        seen.append(sorted(t.get("name") for t in (tools or []) if isinstance(t, dict)))
        if i == 0:
            calls = [ToolCall(id="c1", name="stack_plan", arguments={"path": str(arrived)})]
        elif i == 1:
            said = next(str(m.content) for m in reversed(messages or []) if '{"plan_id"' in str(m.content))
            calls = [ToolCall(id="c2", name="files_move", arguments=_call_of(said))]
        else:
            calls = []
        resp = LLMResponse(text="" if calls else "Done.", tool_calls=calls)
        if not calls:
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    return fake_stream


def _fire(app, p, rule, path: Path) -> SessionRow:
    async def go():
        out = await starts.hub_for(app.state.reflex_router).signal("file", file_context([str(path)], rule_id=rule.id))
        assert out and out[0]["ok"], out
        sid = out[0]["session_id"]
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            with session_scope(p.engine) as db:
                row = db.get(SessionRow, sid)
                if row is not None and row.finished_at is not None:
                    db.expunge(row)
                    return row
            await asyncio.sleep(0.05)
        raise AssertionError("the rule's run did not finish")

    return asyncio.run(go())


def test_a_watched_folder_sorts_a_new_statement_where_the_last_one_went(desk):
    app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    rule = p.reflex.add(name="Intake sorter", source="file", match="", action="session",
                        task_template=SORT_TASK, agent_name="builder", workspace_root=str(ws),
                        start={"path": str(ws)})
    # The rule's kept OK for its moves (what Keep it on its rehearsal writes).
    p.grants.create("rule", rule.id, "files_move", "", L.ok_label("files_move", "move"))
    arrived = _write(ws, "nw_feb.txt")
    seen: list = []
    p.router.stream = _scripted(arrived, seen)

    run = _fire(app, p, rule, arrived)
    assert set(SORT_RULE_TOOLS) <= set(seen[0]), "the rule's run holds the sorting tools"
    # The door wrote what started the run and what the rule's own words ask.
    options = json.loads(run.options_json)
    assert options["rule_files"] == [str(arrived)] and options["rule_sorts"] is True
    moved = ws / "Money" / "Northwind" / "nw_feb.txt"
    assert moved.is_file() and not arrived.exists() and not (ws / "Statements").exists()
    with session_scope(p.engine) as db:
        (inv,) = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.session_id == run.id)).all()
                  if r.tool == "files_move"]
        assert inv.ok, inv.output
        meta = json.loads(db.get(UndoJournal, inv.id).pre_inline)
    assert meta["placed"] == [{"key": "bank statement|northwind bank", "folder": str(moved.parent),
                               "local_only": False}]

    # The rule's own move never starts it again; a file the user drops there does.
    assert starts.own_output(p.engine, rule, [str(moved)]) == {starts._norm(str(moved))}  # noqa: SLF001
    # Only THIS rule's runs: what it moved there is new to another rule.
    other = SimpleNamespace(id="rule_other", name="Intake summaries")
    assert starts.own_output(p.engine, other, [str(moved)]) == set()
    moved.write_text("a file the user dropped with this name", encoding="utf-8")
    assert starts.own_output(p.engine, rule, [str(moved)]) == set()


# --------------------------------------------------------------------------- #
# only a rule's own run, only its own plan
# --------------------------------------------------------------------------- #
def test_only_a_rules_own_run_carries_out_its_plan_and_only_that_plan(desk):
    _app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    arrived = _write(ws, "nw_feb.txt")
    sid = _run_row(p, ws, arrived=[arrived])

    # A chat's plan made in this very turn: still refused (the user has not seen it).
    chat = _invoke(p, "stack_plan", {"path": str(ws), "files": [str(arrived)]}, _chat_ctx(p, ws, "turn-x"))
    refused = _invoke(p, "files_move", _call_of_card(chat), _chat_ctx(p, ws, "turn-x"))
    assert not refused.ok and "made in this reply" in refused.error
    # An agent's run that no rule started: refused the same way.
    other = _run_row(p, ws, rule_id="")
    plain = _invoke(p, "stack_plan", {"path": str(ws), "files": [str(arrived)]}, _run_ctx(p, ws, other))
    assert "Do not move the files yourself" in plain.output
    refused = _invoke(p, "files_move", _call_of_card(plain), _run_ctx(p, ws, other))
    assert not refused.ok and "made in this reply" in refused.error
    assert arrived.exists()

    # The rule's run: told to carry it out, with the moves written out.
    made = _invoke(p, "stack_plan", {"path": str(arrived)}, _run_ctx(p, ws, sid))
    assert made.ok, made.error
    assert "ONE files_move call" in made.output and "Do not move the files yourself" not in made.output
    call = _call_of(made.output)
    assert [r["from"] for r in made.data["stack_plan"]["rows"]] == ["nw_feb.txt"]

    # Not a move its plan holds: refused, nothing moved.
    off = {**call, "moves": [{"from": str(arrived), "to": str(ws / "Elsewhere" / "nw_feb.txt")}]}
    res = _invoke(p, "files_move", off, _run_ctx(p, ws, sid))
    assert not res.ok and "a rule's run moves files only as its plan says" in res.error
    # No plan at all: refused.
    res = _invoke(p, "files_move", {"moves": call["moves"]}, _run_ctx(p, ws, sid))
    assert not res.ok and res.error == FM.RULE_NEEDS_PLAN
    assert arrived.exists()

    res = _invoke(p, "files_move", call, _run_ctx(p, ws, sid))
    assert res.ok, res.error
    assert (ws / "Money" / "Northwind" / "nw_feb.txt").is_file()


def _call_of_card(result) -> dict:
    """The moves Confirm would send for a chat's plan."""
    from iron_jarvis.documents import folder_sort as F

    assert result.ok, result.error
    card = result.data["stack_plan"]
    return {"plan_id": card["plan_id"], "moves": F.moves_of({"root": card["root"]}, F.check_rows(card["rows"]))}


def test_a_rules_run_plans_and_moves_only_the_files_whose_arrival_started_it(desk):
    from iron_jarvis.documents import stack as S

    _app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    mine = _write(ws / "Kept by me", "cp_jan.txt")  # filed by the user in a folder of their own
    there = _write(ws, "hb_feb.txt")  # already in the folder before this file arrived
    arrived = _write(ws, "nw_feb.txt")
    sid = _run_row(p, ws, arrived=[arrived])
    ctx = _run_ctx(p, ws, sid)

    # The whole folder asked for: only the file that arrived is planned.
    made = _invoke(p, "stack_plan", {"path": str(ws)}, ctx)
    assert made.ok, made.error
    assert [r["from"] for r in made.data["stack_plan"]["rows"]] == ["nw_feb.txt"]
    # A file that did not arrive, asked for in any way: refused, nothing planned.
    for args in ({"path": str(ws), "files": [str(mine)]}, {"path": str(mine)},
                 {"path": str(ws), "files": [str(arrived), str(there)]}):
        res = _invoke(p, "stack_plan", args, ctx)
        assert not res.ok and "is not one of them" in res.error and "Nothing was planned or moved" in res.error, args
    # A rule's run with no file recorded plans nothing.
    none = _invoke(p, "stack_plan", {"path": str(ws)}, _run_ctx(p, ws, _run_row(p, ws, arrived=[])))
    assert not none.ok and none.error == FM.RULE_NO_ARRIVALS
    # Nor does one whose file is gone before it plans it, said in plain words.
    gone = _invoke(p, "stack_plan", {"path": str(ws)}, _run_ctx(p, ws, _run_row(p, ws, arrived=[ws / "gone.txt"])))
    assert not gone.ok and gone.error.startswith("None of those files can be sorted in "), gone.error
    assert gone.error.endswith(" Nothing was moved."), gone.error

    # Even a plan of this run that held the user's files (made any other way)
    # moves none of them: every move is of a file that arrived.
    whole = _invoke(p, "stack_plan", {"path": str(ws)}, _chat_ctx(p, ws, "turn-w"))
    plan = S.load_plan(p.config.home, whole.data["plan_id"])
    plan[FM.RULE_RUN_KEY] = sid
    S.save_plan(p.config.home, plan)
    res = _invoke(p, "files_move", _call_of_card(whole), ctx)
    assert not res.ok and "is not one of them" in res.error and "Nothing was moved" in res.error, res.error

    res = _invoke(p, "files_move", _call_of(made.output), ctx)
    assert res.ok, res.error
    assert (ws / "Money" / "Northwind" / "nw_feb.txt").is_file()
    assert mine.is_file() and there.is_file(), "nothing else of the folder moved"


def test_a_rules_run_carries_out_only_a_plan_it_made_itself(desk):
    _app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    arrived = _write(ws, "nw_feb.txt")
    sid = _run_row(p, ws, arrived=[arrived])
    ctx = _run_ctx(p, ws, sid)

    # A chat's plan for the same folder and file, left on its card (made in
    # an earlier turn, so a chat could carry it out): never this run's.
    chat = _invoke(p, "stack_plan", {"path": str(ws), "files": [str(arrived)]}, _chat_ctx(p, ws, "turn-x"))
    res = _invoke(p, "files_move", _call_of_card(chat), ctx)
    assert not res.ok and res.error == FM.RULE_OWN_PLAN
    # Another run of the same rule made this one: not this run's either.
    theirs = _invoke(p, "stack_plan", {"path": str(arrived)}, _run_ctx(p, ws, _run_row(p, ws, arrived=[arrived])))
    res = _invoke(p, "files_move", _call_of(theirs.output), ctx)
    assert not res.ok and res.error == FM.RULE_OWN_PLAN
    # Its rehearsal says the same.
    reh = _run_ctx(p, ws, _run_row(p, ws, arrived=[arrived]))
    reh.rehearsal_id = "reh_sorter"
    out = _invoke(p, "files_move", _call_of_card(chat), reh)
    assert FM.RULE_OWN_PLAN in (out.error or out.output)
    assert arrived.exists()


def test_what_a_rules_run_is_refused_is_said_in_plain_words():
    from iron_jarvis.documents.files_move import Move, MovePlan, MoveRefused, off_plan

    plain = Path("/Intake")
    words = [FM.RULE_NEEDS_PLAN, FM.RULE_OWN_PLAN, FM.RULE_NO_ARRIVALS, FM.not_arrived_words(plain / "a.txt"),
             FM.not_arrived_words(plain / "a.txt", planned=False)]
    with pytest.raises(MoveRefused) as refused:
        off_plan({"root": str(plain), "rows": []}, MovePlan(moves=[Move(src=plain / "a.txt", dst=plain / "B" / "a.txt")]))
    words.append(str(refused.value))
    for w in words:
        # A refused rehearsal step shows its sentence on the card and the phone.
        assert not re.search(r"\b[a-z]+_[a-z_]+\b", w) and "stack" not in w.lower(), w


def test_a_rules_rehearsal_says_what_its_live_run_would_refuse(desk):
    _app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    arrived = _write(ws, "nw_feb.txt")
    sid = _run_row(p, ws, arrived=[arrived])
    ctx = _run_ctx(p, ws, sid)
    ctx.rehearsal_id = "reh_sorter"
    made = _invoke(p, "stack_plan", {"path": str(arrived)}, ctx)  # it only reads: it runs
    call = _call_of(made.output)
    held = _invoke(p, "files_move", call, ctx)
    off = _invoke(p, "files_move", {**call, "moves": [{"from": str(arrived), "to": str(ws / "Elsewhere" / "x.txt")}]},
                  ctx)
    none = _invoke(p, "files_move", {"moves": call["moves"]}, ctx)
    assert arrived.exists(), "a rehearsal moves nothing"
    with session_scope(p.engine) as db:
        rows = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.session_id == sid)).all()
                if r.tool == "files_move"]
    assert [r.would for r in rows] == ["run", "refuse", "refuse"], [(r.would, r.output) for r in rows]
    assert "Would move 1 file: nw_feb.txt to" in rows[0].output
    assert "moves files only as its plan says" in (off.error or off.output)
    assert FM.RULE_NEEDS_PLAN in (none.error or none.output)
    assert held.ok


def test_an_arrival_that_is_a_copy_of_a_file_already_there_is_set_aside(desk):
    _app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    copy = ws / "nw_jan (1).txt"
    copy.write_bytes((ws / "Money" / "Northwind" / "nw_jan.txt").read_bytes())
    made = _invoke(p, "stack_plan", {"path": str(copy)}, _run_ctx(p, ws, _run_row(p, ws, arrived=[copy])))
    (row,) = made.data["stack_plan"]["rows"]
    assert row["trash"] is True and row["same_as"] == "Money/Northwind/nw_jan.txt", row


def test_an_undo_of_a_sorting_rules_move_stays_undone(desk):
    from datetime import timedelta
    from types import SimpleNamespace

    from iron_jarvis.core.ids import utcnow

    _app, p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    rule = SimpleNamespace(id="rule_sorter", name="Intake sorter")
    arrived = _write(ws, "nw_feb.txt")
    copy = ws / "nw_jan (1).txt"  # a copy of a file already there: set aside
    copy.write_bytes((ws / "Money" / "Northwind" / "nw_jan.txt").read_bytes())
    sid = _run_row(p, ws, arrived=[arrived, copy], origin=f"reflex:{rule.name}")
    ctx = _run_ctx(p, ws, sid)
    made = _invoke(p, "stack_plan", {"path": str(ws)}, ctx)
    res = _invoke(p, "files_move", _call_of(made.output), ctx)
    assert res.ok, res.error
    assert not arrived.exists() and not copy.exists()
    with session_scope(p.engine) as db:
        (inv,) = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.session_id == sid)).all()
                  if r.tool == "files_move"]
    undone = client.post(f"/undo/{inv.id}")
    assert undone.status_code == 200, undone.text
    assert arrived.is_file() and copy.is_file(), "the Undo put both back"

    # The watcher forgets a file that left its folder, so both are new to it:
    # they are the rule's own, and it does not sort them again.
    back = {starts._norm(str(arrived)), starts._norm(str(copy))}  # noqa: SLF001
    assert starts.own_output(p.engine, rule, [str(arrived), str(copy)]) == back
    # A run older than the days a rule's runs are read for, undone now: the same.
    with session_scope(p.engine) as db:
        row = db.get(SessionRow, sid)
        row.created_at = utcnow() - timedelta(days=starts.OWN_RUNS_DAYS + 1)
        db.add(row)
        db.commit()
    assert starts.own_output(p.engine, rule, [str(arrived), str(copy)]) == back
    # A file the user drops in either place starts the rule as any new file does.
    arrived.write_text("a file the user dropped with this name", encoding="utf-8")
    copy.write_text("another file the user dropped", encoding="utf-8")
    assert starts.own_output(p.engine, rule, [str(arrived), str(copy)]) == set()


def test_a_file_any_undo_puts_back_in_the_watched_folder_starts_nothing(desk):
    """Review 2 (idea 31-c): the watcher forgets a file that left its folder,
    so a file ANY Undo puts back is new to it, and a sorting rule would move
    it again, taking the Undo away. Every door of that kind: a sort made in a
    chat undone from the chat (``/undo``) or from its card, and a rename
    undone. A file the user drops with other bytes in a place a sort's Undo
    freed still starts the rule; an Undo older than the days read does not
    count."""
    from datetime import timedelta

    from iron_jarvis.core.ids import utcnow

    _app, p, client, ws, _planner = desk
    rule = SimpleNamespace(id="rule_sorter", name="Intake sorter")
    norm = starts._norm  # noqa: SLF001
    assert starts.PUT_BACK_KINDS[0] == FM.UNDO_KIND

    def _action(tool: str) -> str:
        with session_scope(p.engine) as db:
            rows = [r for r in db.exec(select(ToolInvocation)).all() if r.tool == tool and r.undone_at is None]
        return rows[-1].id

    # A sort made in a chat (Confirm on its card), undone from the chat.
    _first_sort(p, client, ws)
    jan = ws / "nw_jan.txt"
    assert client.post(f"/undo/{_action('files_move')}").status_code == 200
    assert jan.is_file()
    # The same sort's card, Confirm then the card's own Undo.
    feb = _write(ws, "nw_feb.txt")
    card = _invoke(p, "stack_plan", {"path": str(ws), "files": [str(feb)]}, _chat_ctx(p, ws, "turn-2")).data["stack_plan"]
    assert client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code == 200
    assert not feb.exists()
    assert client.post(f"/documents/stack/{card['plan_id']}/undo").status_code == 200
    assert feb.is_file()
    # A rename into another folder, undone.
    bill = _write(ws, "cp_jan.txt")
    (ws / "Bills").mkdir()
    renamed = _invoke(p, "rename_file", {"path": "cp_jan.txt", "new_path": "Bills/cp_jan.txt"}, _chat_ctx(p, ws, "turn-3"))
    assert renamed.ok and not bill.exists(), renamed.error
    assert client.post(f"/undo/{_action('rename_file')}").status_code == 200
    assert bill.is_file()

    put_back = [str(jan), str(feb), str(bill)]
    assert starts.own_output(p.engine, rule, put_back) == {norm(x) for x in put_back}
    # The user's own file in a place a sort's Undo freed: other bytes, new.
    jan.write_text("a file the user dropped with this name", encoding="utf-8")
    assert starts.own_output(p.engine, rule, put_back) == {norm(str(feb)), norm(str(bill))}
    # An Undo older than the days read: new again, as any file is.
    with session_scope(p.engine) as db:
        for j in db.exec(select(UndoJournal).where(UndoJournal.applied_at.is_not(None))).all():  # type: ignore[union-attr]
            j.applied_at = utcnow() - timedelta(days=starts.OWN_RUNS_DAYS + 1)
            db.add(j)
        db.commit()
    assert starts.own_output(p.engine, rule, put_back) == set()


def test_an_arrival_takes_in_only_a_file_of_its_own_name_as_the_disk_compares_names(tmp_path, monkeypatch):
    """Review 2 (idea 31-c): the files that arrived are matched by name the
    way the disk compares names. On a disk that tells cases apart (Linux's),
    an arrival "report.txt" never takes in a "Report.txt" the user had."""
    import os

    from iron_jarvis.core import pathcase
    from iron_jarvis.documents import folder_sort as F

    (tmp_path / "Report.txt").write_text("the user's own report", encoding="utf-8")
    planned = [e.rel for e in F.prepare(tmp_path, None, only=["report.txt"]).entries]
    assert planned == (["Report.txt"] if os.name == "nt" else []), "this disk's own comparison"
    monkeypatch.setattr(pathcase, "fold", lambda text: str(text))  # a disk that tells cases apart
    assert F.prepare(tmp_path, None, only=["report.txt"]).entries == []


def test_a_file_outside_the_folder_is_never_planned_with_it(desk):
    _app, p, _client, ws, _planner = desk
    inbox = ws / "Inbox"
    inbox.mkdir()
    stray = _write(ws, "nw_feb.txt")
    res = _invoke(p, "stack_plan", {"path": str(inbox), "files": [str(stray)]}, _chat_ctx(p, ws, "turn-1"))
    assert not res.ok and "is not inside" in res.error and "Nothing was planned or moved" in res.error
    assert stray.exists()


def test_a_sorting_rule_moves_a_pdf_whole_and_never_reads_it_page_by_page(desk, monkeypatch):
    from fpdf import FPDF

    from .test_leap31c_learned_folder import ScanPlanner

    _app, p, _client, ws, _planner = desk
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for _ in range(4):
        pdf.add_page()
        pdf.cell(0, 8, "Northwind Bank statement", new_x="LMARGIN", new_y="NEXT")
    scan = ws / "nw_apr.pdf"
    pdf.output(str(scan))
    from iron_jarvis.documents import stack as S

    def _no_scan_plan(*_a, **_k):
        raise AssertionError("a rule's run reads no page of a scan and makes no scan plan")

    # No card is shown in a rule's run, so no page is read for a scan plan
    # and no planning call is made over its pages.
    monkeypatch.setattr(S, "read_pages", _no_scan_plan)
    monkeypatch.setattr(S, "plan_pages_async", _no_scan_plan)
    sid = _run_row(p, ws, arrived=[scan])
    # Given as the folder's arrival, or by its own path (the natural first
    # call): the same plan, the PDF moved whole.
    for args in ({"path": str(ws), "files": [str(scan)]}, {"path": str(scan)}):
        made = _invoke(p, "stack_plan", args, _run_ctx(p, ws, sid))
        assert made.ok, made.error
        card = made.data["stack_plan"]
        assert card["kind"] == "folder_sort" and [r["from"] for r in card["rows"]] == ["nw_apr.pdf"], args
        assert card["rows"][0]["to"] == "Statements/nw_apr.pdf", "moved whole"
        assert '{"plan_id"' in made.output, "the run is told the one files_move call that moves it"
    assert "stack_apply" not in SORT_RULE_TOOLS, "a sorting rule's run never holds the scan's Confirm"

    # In a chat, the same PDF still gets its scan plan (31-a), on its card.
    monkeypatch.undo()
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    made = _invoke(p, "stack_plan", {"path": str(scan)}, _chat_ctx(p, ws, "turn-1"))
    assert made.ok, made.error
    assert made.data["stack_plan"]["kind"] == "stack"


# --------------------------------------------------------------------------- #
# the Limits and the rehearsal
# --------------------------------------------------------------------------- #
def test_a_move_outside_the_rules_limits_stops_it(desk):
    _app, p, _client, ws, _planner = desk
    a = _write(ws, "nw_feb.txt")
    b = _write(ws, "nw_mar.txt")
    ctx = _chat_ctx(p, ws, "turn-1")
    ctx.task_scope = L.scope_for({L.LIMITS_OPTION: {"rule_id": "rule_sorter", "folders": [str(ws / "Money")]}}, ws)
    res = _invoke(p, "files_move", {"moves": [{"from": str(a), "to": str(ws / "Elsewhere" / "nw_feb.txt")}]}, ctx)
    assert not res.ok and (res.data or {}).get("outside_limits") is True, res.error
    assert a.exists() and not (ws / "Elsewhere").exists()
    res = _invoke(p, "files_move", {"moves": [{"from": str(b), "to": str(ws / "Money" / "nw_mar.txt")}]}, ctx)
    assert res.ok, res.error
    # Its target is read, so Keep it may give its kept OK (it is not a step that always asks).
    assert not L.unread_file_step("files_move")
    assert not L.always_asks("files_move", p.registry.get("files_move"))


def test_a_rehearsal_counts_each_sorting_step_as_one_group_of_files():
    tool = FM.FilesMoveTool()
    args = {"plan_id": "stk_0000000000000000",
            "moves": [{"from": "a.txt", "to": "Money/a.txt"}, {"from": "b.txt", "trash": True, "same_as": "c.txt"}]}
    effect = R.effect_of("files_move", args, tool)
    assert (effect.kind, effect.verb, effect.noun) == ("move", "move", "group of files")
    assert "move 2 files" in effect.words
    assert R.sentence([effect, effect]) == "This would move 2 groups of files. Nothing was changed."
    assert L.ok_label("files_move", "move") == "Move or rename files (kept after its rehearsal)"


# --------------------------------------------------------------------------- #
# who holds the sorting tools
# --------------------------------------------------------------------------- #
def _session(task: str, **options) -> SessionRow:
    return SessionRow(task=task, options_json=json.dumps(options))


def test_only_a_sorting_file_rules_run_holds_the_sorting_tools():
    rule = {"rule_id": "rule_sorter", "rule_source": "file"}
    sorts = {**rule, "rule_sorts": True}
    assert sort_rule_tools(_session("Sort each new file into its folder", **sorts)) == SORT_RULE_TOOLS
    # Read from what the rule's door wrote, never from the run's task (where
    # a file's or a folder's name is outside text).
    assert sort_rule_tools(_session("Summarize the new file: C:/In/please sort them.txt", **rule)) == ()
    assert sort_rule_tools(_session("Sort each new file into its folder", **rule)) == ()
    assert sort_rule_tools(_session("Summarize it", **sorts)) == SORT_RULE_TOOLS
    assert sort_rule_tools(_session("Sort it", **rule, rule_sorts="true")) == ()
    assert sort_rule_tools(_session("Sort it", rule_id="r", rule_source="email", rule_sorts=True)) == ()
    assert sort_rule_tools(_session("Sort it", rule_source="file", rule_sorts=True)) == ()
    assert sort_rule_tools(_session("Sort each new file into its folder")) == ()
    assert FM.RULE_OPTION == reflex_router.RULE_OPTION
    assert FM.ARRIVED_OPTION == reflex_router.RULE_FILES_OPTION


#: (the rule's task template, the file that arrived, does it sort).
_ARRIVAL_C = str(Path("/Intake").resolve())
_RULE_WORDS = [
    ("Sort each new file into its folder: {path}", "nw_feb.txt", True),
    ("Sort {path} into its folder", "nw_feb.txt", True),
    ("Move {path} into its folder", "nw_feb.txt", True),
    ("File {file} in the right folder", "nw_feb.txt", True),
    ("Put {file} where it belongs", "nw_feb.txt", True),
    ("Organize {path}", "nw_feb.txt", True),
    ("Move the new file into its folder", "nw_feb.txt", True),
    ("Put new scans in their folders", "nw_feb.txt", True),
    ("File the new statements away", "nw_feb.txt", True),
    # A name read from outside never decides it, either way.
    ("Sort the new file into its folder: {path}", "never sort this.pdf", True),
    ("Summarize the new file: {path}", "please sort them.txt", False),
    ("Summarize the new file: {path}", "file them away.pdf", False),
    ("Summarize {file} for me", "put it where it belongs.txt", False),
    ("Summarize the new file: {path}", str(Path("Sort these") / "report.txt"), False),
    ("Move {path} to the archive folder", "nw_feb.txt", False),
    ("Sort {path} by date", "nw_feb.txt", False),
    ("Don't sort {path}, just tell me it arrived", "nw_feb.txt", False),
    # Review 3: a place word the first list missed, and words about the
    # file's CONTENTS, never where it goes.
    ("Move {path} to the right subfolder", "nw_feb.txt", True),
    ("Put {file} in the matching folder", "nw_feb.txt", True),
    ("Organize the details of {file} into my budget spreadsheet", "nw_feb.txt", False),
    ("File {file} under the client name", "nw_feb.txt", False),
]


@pytest.mark.parametrize("template, name, want", _RULE_WORDS)
def test_a_file_rules_own_words_decide_it_never_a_files_name(template, name, want):
    from types import SimpleNamespace

    arrived = str(Path(_ARRIVAL_C) / name)
    rule = SimpleNamespace(source="file", task_template=template)
    options = reflex_router.file_rule_options(rule, file_context([arrived], rule_id="r"))
    assert (options.get(reflex_router.RULE_SORTS_OPTION) is True) is want, reflex_router.rule_words(template)
    assert options[reflex_router.RULE_FILES_OPTION] == [arrived], "the run names the file that started it"
    # The run's task holds the outside name; arming never reads it.
    run = _session(reflex_router._render(template, file_context([arrived], rule_id="r")),  # noqa: SLF001
                   rule_id="r", rule_source="file", **options)
    assert (sort_rule_tools(run) == SORT_RULE_TOOLS) is want


def test_only_a_file_rule_names_its_arrivals_and_one_start_names_each_of_its_files():
    from types import SimpleNamespace

    a, b = str(Path(_ARRIVAL_C) / "a.txt"), str(Path(_ARRIVAL_C) / "b.txt")
    both = reflex_router.file_rule_options(SimpleNamespace(source="file", task_template="Sort it"),
                                           file_context([a, b], rule_id="r"))
    assert both == {reflex_router.RULE_FILES_OPTION: [a, b], reflex_router.RULE_SORTS_OPTION: True}
    for source in ("email", "webhook", "download", ""):
        rule = SimpleNamespace(source=source, task_template="Sort it")
        assert reflex_router.file_rule_options(rule, {"path": a}) == {}, source


@pytest.mark.parametrize("text, want", [
    ("Sort each new file into its folder", True),
    ("organize the incoming scans", True),
    ("tidy up the new documents", True),
    ("put each file where it belongs", True),
    ("move each new file into its folder", True),
    ("move it to the archive folder", False),
    ("sort the new files by name", False),
    ("summarize the new file and email me", False),
    ("never sort it", False),
    # Review 3: every place word, and a bare verb only for the file itself.
    ("Sort it", True),
    ("File it", True),
    ("Sort it and tell me where it went", True),
    ("sort each new scan by sender", True),
    ("Move it to the right subfolder", True),
    ("Put it in the matching folder", True),
    ("put them into separate subfolders", True),
    ("Organize the details of it into my budget spreadsheet", False),
    ("Tidy up the formatting of it and save a copy", False),
    ("Sort out the totals in it and email me a summary", False),
    ("File it under the client name", False),
    ("sort the new files into my spreadsheet", False),
    ("sort it by date", False),
])
def test_what_counts_as_sorting_what_arrives(text, want):
    assert wants_sort_arrivals(text) is want


# --------------------------------------------------------------------------- #
# review 3: every kind of Undo that puts a file back, read
# --------------------------------------------------------------------------- #
def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _undone_row(p, tool: str, kind: str, meta: dict, *, pre_sha256: "str | None" = None) -> None:
    """An Undo journal row whose Undo was made now (as ``perform_undo``
    stamps it), in the shape its tool writes."""
    from iron_jarvis.core.ids import utcnow

    with session_scope(p.engine) as db:
        inv = ToolInvocation(session_id="chat", agent_run_id="chat", tool=tool, ok=True)
        db.add(inv)
        db.add(UndoJournal(action_id=inv.id, session_id="chat", tool=tool, kind=kind, applied_at=utcnow(),
                           pre_sha256=pre_sha256, pre_inline=json.dumps(meta)))
        db.commit()


def test_each_kind_of_undo_that_may_leave_a_file_is_read(desk, tmp_path):
    """Review 3: EVERY kind of :data:`starts.PUT_BACK_KINDS` is read, each
    in the shape its tool writes: a sort's old place, a rename's old name, a
    download's old place, a file a patch removed, a before-copy written back
    (a file, a note). Each counts with the bytes it was left with; a kind
    that keeps no bytes (a rename) counts by its place. What leaves no file
    is not read: a download's copy (its Undo trashes it), a file a patch
    made or changed in place."""
    import base64

    from iron_jarvis.tools.undo import sha256_target

    _app, p, _client, ws, _planner = desk
    rule = SimpleNamespace(id="rule_sorter", name="Intake sorter")
    norm = starts._norm  # noqa: SLF001
    elsewhere = tmp_path / "Elsewhere"
    files = {kind: _write(ws, f"nw_{i:02d}.txt", kind) for i, kind in enumerate(starts.PUT_BACK_KINDS)}
    rel = {k: f.name for k, f in files.items()}
    samples = {
        "files_rename": ("files_move", {"moves": [{"from": str(files["files_rename"]),
                                                    "to": str(elsewhere / "a.txt"),
                                                    "sha256": _sha(files["files_rename"])}]}, None),
        "file_rename": ("rename_file", {"path": str(elsewhere / "b.txt"), "mode": "rename",
                                        "rename_from": str(files["file_rename"])}, None),
        "download_change": ("download_manage", {"action": "move", "from": str(files["download_change"]),
                                                "to": str(elsewhere / "c.txt"),
                                                "print": {"size": files["download_change"].stat().st_size,
                                                          "sha256": _sha(files["download_change"])}}, None),
        "files_patch": ("apply_patch", {"workspace": str(ws), "files": [
            {"path": rel["files_patch"], "existed": True, "post_sha256": None,
             "data": base64.b64encode(files["files_patch"].read_bytes()).decode("ascii")}]}, None),
        "file_restore": ("write_file", {"workspace": str(ws), "path": rel["file_restore"], "mode": "raw"},
                         _sha(files["file_restore"])),
        "memory_restore": ("ltm_append", {"path": str(files["memory_restore"]), "mode": "text"},
                           sha256_target(files["memory_restore"], "text")),
    }
    assert set(samples) == set(starts.PUT_BACK_KINDS), "each kind read has its sample here"
    for kind, (tool, meta, pre) in samples.items():
        _undone_row(p, tool, kind, meta, pre_sha256=pre)
    # What leaves no file: a download's copy, a file a patch made or changed.
    copy = _write(ws, "hb_copy.txt")
    made = _write(ws, "hb_made.txt")
    changed = _write(ws, "hb_changed.txt")
    _undone_row(p, "download_manage", "download_change", {"action": "copy", "from": str(copy),
                                                          "to": str(elsewhere / "copy.txt"), "print": {}})
    _undone_row(p, "apply_patch", "files_patch", {"workspace": str(ws), "files": [
        {"path": made.name, "existed": False, "post_sha256": _sha(made), "data": None},
        {"path": changed.name, "existed": True, "post_sha256": _sha(changed), "data": None}]})

    paths = [str(f) for f in files.values()] + [str(copy), str(made), str(changed)]
    assert starts.own_output(p.engine, rule, paths) == {norm(str(f)) for f in files.values()}
    # Other bytes in each place: new, except where only the place is known.
    for f in files.values():
        f.write_text("a file the user dropped with this name", encoding="utf-8")
    assert starts.own_output(p.engine, rule, paths) == {norm(str(files["file_rename"]))}


def _census_of_undo_kinds() -> set[str]:
    """Every Undo journal kind the source names: a ``kind`` given to
    ``make_file_descriptor`` or ``UndoJournal``, a ``"kind"`` written in a
    ``capture_undo`` (or by a constant named ``*UNDO_KIND`` anywhere), the
    kinds ``routes/undo.perform_undo`` branches on, and the phone's lists."""
    import ast

    from iron_jarvis.phone import allowed as A

    root = Path(starts.__file__).resolve().parents[1]
    trees = {}
    #: Each module's own top-level names, and every string constant by name.
    local: dict[Path, dict[str, ast.AST]] = {}
    consts: dict[str, set[str]] = {}
    for f in root.rglob("*.py"):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        trees[f] = tree
        local[f] = {}
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):  # "import X as Y": Y is X
                local[f].update({a.asname: ast.Name(id=a.name) for a in node.names if a.asname})
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                local[f][node.targets[0].id] = node.value
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    consts.setdefault(node.targets[0].id, set()).add(node.value.value)

    def value(v, f: Path, depth: int = 0) -> "str | None":
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            return v.value
        if depth > 4:
            return None
        if isinstance(v, ast.Name) and v.id in local[f]:
            return value(local[f][v.id], f, depth + 1)  # the module's own name first
        name = v.id if isinstance(v, ast.Name) else v.attr if isinstance(v, ast.Attribute) else ""
        found = consts.get(name) or set()
        return next(iter(found)) if len(found) == 1 else None

    kinds: set[str] = set()
    for f, tree in trees.items():
        captures = [n for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "capture_undo"]
        inside = {id(x) for fn in captures for x in ast.walk(fn)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                callee = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                if callee in ("make_file_descriptor", "UndoJournal"):
                    kinds |= {k for kw in n.keywords if kw.arg == "kind" for k in [value(kw.value, f)] if k}
            elif isinstance(n, ast.Dict):
                for k, v in zip(n.keys, n.values):
                    if not (isinstance(k, ast.Constant) and k.value == "kind"):
                        continue
                    named = isinstance(v, (ast.Name, ast.Attribute)) and (
                        getattr(v, "id", getattr(v, "attr", "")).endswith("UNDO_KIND")
                        or getattr(v, "id", getattr(v, "attr", "")) == "RECORD_RESTORE")
                    if id(n) in inside or named:
                        got = value(v, f)
                        if got:
                            kinds.add(got)
    undo_route = (root / "daemon" / "routes" / "undo.py").read_text(encoding="utf-8")
    kinds |= set(re.findall(r'journal_kind == "(\w+)"', undo_route))
    return kinds | A.PHONE_UNDO_JOURNAL_KINDS | A.PC_UNDO_JOURNAL_KINDS | {A.RECORD_JOURNAL_KIND}


def test_every_undo_kind_is_read_or_named_as_leaving_no_file():
    """Review 3: a kind of Undo added later must be read for what it puts
    back (:data:`starts.PUT_BACK_KINDS`) or named as leaving no file
    (:data:`starts.NO_PUT_BACK_KINDS`), never neither."""
    from iron_jarvis.tools import undo as TU

    census = _census_of_undo_kinds()
    # The census sees the kinds of every way a file comes back.
    assert {FM.UNDO_KIND, TU.PATCH_UNDO_KIND, "file_rename", "download_change", "file_restore",
            "memory_restore", "file_delete", "files_delete", "secret_restore"} <= census, census
    put, none = set(starts.PUT_BACK_KINDS), set(starts.NO_PUT_BACK_KINDS)
    assert not put & none
    assert sorted(census - put - none) == [], "a kind of Undo nobody read"
    assert set(starts.MOVE_KINDS) <= put


def test_a_download_moved_away_or_a_file_a_patch_removed_is_not_new_once_undone(desk, tmp_path):
    """Review 3, the reviewer's own case, through the real tools and the
    real Undo: a download moved out of the watched folder, then "undo that",
    comes back and starts nothing; so does a file a coding tool's patch
    removed. A file the user drops in either place with other bytes starts
    the rule as any new file does."""
    _app, p, client, ws, _planner = desk
    rule = SimpleNamespace(id="rule_sorter", name="Downloads sorter")
    norm = starts._norm  # noqa: SLF001
    report = ws / "report.pdf"
    report.write_bytes(b"%PDF-1.4 a downloaded file")
    entry = p.browser.downloads.record({
        "download_id": 31, "filename": str(report), "local_path": str(report),
        "final_url": "https://downloads.example.com/report.pdf", "bytes": report.stat().st_size,
        "mime": "application/pdf", "timestamp": "2026-12-13T09:00:00+00:00",
    })
    elsewhere = tmp_path / "Documents"
    elsewhere.mkdir()
    moved = _invoke(p, "download_manage", {"download": entry["id"], "action": "move", "to": str(elsewhere)},
                    _chat_ctx(p, ws, "turn-1"))
    assert moved.ok and not report.exists(), moved.error
    bill = _write(ws, "cp_feb.txt")
    patch = "*** Begin Patch\n*** Delete File: cp_feb.txt\n*** End Patch\n"
    removed = _invoke(p, "apply_patch", {"patch": patch}, _chat_ctx(p, ws, "turn-2"))
    assert removed.ok and not bill.exists(), removed.error
    with session_scope(p.engine) as db:
        actions = {r.tool: r.id for r in db.exec(select(ToolInvocation)).all()}
    for tool in ("download_manage", "apply_patch"):
        res = client.post(f"/undo/{actions[tool]}")
        assert res.status_code == 200, res.text
    assert report.is_file() and bill.is_file(), "both Undos put the file back"

    back = [str(report), str(bill)]
    assert starts.own_output(p.engine, rule, back) == {norm(x) for x in back}
    report.write_bytes(b"%PDF-1.4 another file the user saved here")
    bill.write_text("a file the user dropped with this name", encoding="utf-8")
    assert starts.own_output(p.engine, rule, back) == set()


# --------------------------------------------------------------------------- #
# review 3: a file Iron Jarvis moved or renamed INSIDE the watched folder
# --------------------------------------------------------------------------- #
def test_a_file_iron_jarvis_moved_or_renamed_inside_the_watched_folder_is_not_new(desk, tmp_path):
    """Review 3: a name the user gave in a chat, or on a sort's card, stays:
    a file Iron Jarvis renamed where it is, or brought up from a folder
    inside, is not new to the rule. A file moved INTO the folder from
    outside is an arrival. Bytes count where they were kept; a change older
    than the days read is not read."""
    from datetime import timedelta

    from iron_jarvis.core.ids import utcnow

    _app, p, client, ws, _planner = desk
    rule = SimpleNamespace(id="rule_sorter", name="Intake sorter")
    norm = starts._norm  # noqa: SLF001
    # A rename in a chat, where the file is.
    _write(ws, "nw_jan.txt")
    assert _invoke(p, "rename_file", {"path": "nw_jan.txt", "new_path": "Northwind January.txt"},
                   _chat_ctx(p, ws, "turn-1")).ok
    renamed = ws / "Northwind January.txt"
    # A file brought up from a folder inside.
    _write(ws / "Old", "cp_jan.txt")
    assert _invoke(p, "rename_file", {"path": "Old/cp_jan.txt", "new_path": str(ws / "cp_jan.txt")},
                   _chat_ctx(p, ws, "turn-2")).ok
    up = ws / "cp_jan.txt"
    # A sort's card that keeps a file in the folder under a new name.
    _write(ws, "nw_feb.txt")
    card = _invoke(p, "stack_plan", {"path": str(ws), "files": [str(ws / "nw_feb.txt")]},
                   _chat_ctx(p, ws, "turn-3")).data["stack_plan"]
    res = client.post(f"/documents/stack/{card['plan_id']}/move",
                      json={"rows": [{"from": "nw_feb.txt", "to": "Northwind February.txt"}]})
    assert res.status_code == 200, res.text
    kept = ws / "Northwind February.txt"
    # A download renamed where it is; another moved in from outside.
    def _download(folder: Path, name: str, n: int) -> dict:
        f = folder / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(f"%PDF-1.4 download {n}".encode())
        return p.browser.downloads.record({
            "download_id": n, "filename": str(f), "local_path": str(f),
            "final_url": f"https://downloads.example.com/{n}.pdf", "bytes": f.stat().st_size,
            "mime": "application/pdf", "timestamp": "2026-12-13T09:00:00+00:00",
        })

    here = _download(ws, "hb_mar.pdf", 1)
    assert _invoke(p, "download_manage", {"download": here["id"], "action": "rename", "to": "Harbor March.pdf"},
                   _chat_ctx(p, ws, "turn-4")).ok
    dl_renamed = ws / "Harbor March.pdf"
    outside = _download(tmp_path / "Downloads", "hb_apr.pdf", 2)
    assert _invoke(p, "download_manage", {"download": outside["id"], "action": "move", "to": str(ws)},
                   _chat_ctx(p, ws, "turn-5")).ok
    came_in = ws / "hb_apr.pdf"
    assert all(f.is_file() for f in (renamed, up, kept, dl_renamed, came_in))

    paths = [str(f) for f in (renamed, up, kept, dl_renamed, came_in)]
    mine = {norm(str(f)) for f in (renamed, up, kept, dl_renamed)}
    assert starts.own_output(p.engine, rule, paths, folder=str(ws)) == mine
    assert starts.own_output(p.engine, rule, paths) == set(), "only with the watched folder named"
    # Other bytes where bytes were kept (the card's, the download's): new.
    kept.write_text("a file the user dropped with this name", encoding="utf-8")
    dl_renamed.write_bytes(b"%PDF-1.4 another file the user saved here")
    assert starts.own_output(p.engine, rule, paths, folder=str(ws)) == {norm(str(renamed)), norm(str(up))}
    # A change older than the days read: new, as any file is.
    with session_scope(p.engine) as db:
        for j in db.exec(select(UndoJournal)).all():
            j.created_at = utcnow() - timedelta(days=starts.OWN_RUNS_DAYS + 1)
            db.add(j)
        db.commit()
    assert starts.own_output(p.engine, rule, paths, folder=str(ws)) == set()


def test_the_watched_folder_is_the_part_of_its_path_before_any_pattern(tmp_path):
    norm = starts._norm  # noqa: SLF001

    def watcher(path: str):
        return SimpleNamespace(decoded_config=lambda: {"path": path})

    assert starts.watched_root(watcher(str(tmp_path / "Intake"))) == norm(str(tmp_path / "Intake"))
    assert starts.watched_root(watcher(str(tmp_path / "Intake" / "*.pdf"))) == norm(str(tmp_path / "Intake"))
    assert starts.watched_root(watcher("")) == ""


class _RecordingHub:
    """The hub a rule's watcher hands its files to: it records each start's
    context and starts nothing."""

    def __init__(self, store) -> None:
        self.router = SimpleNamespace(store=store)
        self.calls: list[dict] = []

    async def signal(self, kind, ctx):
        self.calls.append(dict(ctx))
        return [{"ok": True}]


def test_a_rules_watcher_names_each_file_whole_and_starts_nothing_on_a_rename_inside_it(desk):
    """Review 3, through the real watcher and its callback: with ``per_file``
    off, the 20 files of one scan are split into starts that each name
    every file whole, so each is among its run's arrivals (one start used
    to cut its paths at 4,000 characters: the files past the cut were seen
    and never sorted). A file a chat renamed inside the folder starts
    nothing."""
    import threading

    _app, p, _client, ws, _planner = desk
    _write(ws, "nw_jan.txt")
    rule = p.reflex.add(name="Intake sorter", source="file", match="", action="session", task_template=SORT_TASK,
                        agent_name="builder", workspace_root=str(ws), start={"path": str(ws), "per_file": False})
    starts.ensure_file_watcher(p, rule)  # the baseline: nw_jan.txt was there
    hub = _RecordingHub(p.reflex)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    p.sentinels.rule_fire = starts.file_rule_fire(lambda: hub, lambda: loop)

    def scan_twice() -> None:  # new, then settled
        p.sentinels.poll_once(None, rules_only=True)
        p.sentinels.poll_once(None, rules_only=True)

    try:
        assert _invoke(p, "rename_file", {"path": "nw_jan.txt", "new_path": "Northwind January.txt"},
                       _chat_ctx(p, ws, "turn-1")).ok
        scan_twice()
        assert hub.calls == [], "a file renamed inside the folder started the rule"

        length = max(40, 222 - len(str(ws)))
        made = [ws / f"{i:02d} {'x' * (length - 7)}.txt" for i in range(20)]
        for f in made:
            f.write_text("a new file", encoding="utf-8")
        scan_twice()
        assert len(hub.calls) >= 2, "the 20 files fit no one start, whole"
        named: list[str] = []
        for ctx in hub.calls:
            arrived = reflex_router.file_rule_options(rule, ctx)[reflex_router.RULE_FILES_OPTION]
            assert all(Path(a).is_file() for a in arrived), "a path cut in two"
            named += arrived
        assert sorted(named) == sorted(str(f) for f in made)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=30)
        loop.close()


def test_one_starts_context_never_cuts_a_path_in_two():
    """Review 3: the reviewer's 60 paths, 4,739 characters: the context
    names whole paths only, and the split puts each in a start whole."""
    base = Path("/Users/someone/Documents/Intake").resolve()
    paths = [str(base / f"2026-03 statement from a bank number {i:03d}.pdf") for i in range(60)]
    ctx = file_context(paths, rule_id="r")
    rule = SimpleNamespace(source="file", task_template="Sort each new file into its folder")
    arrived = reflex_router.file_rule_options(rule, ctx)[reflex_router.RULE_FILES_OPTION]
    assert arrived == paths[:len(arrived)] and len(ctx["path"]) <= reflex_router.FILE_PATHS_CHARS
    groups = starts.fitting_groups([(i, {"path": x}) for i, x in enumerate(paths)])
    assert [it["path"] for g in groups for _i, it in g] == paths
    for g in groups:
        sub = file_context([it["path"] for _i, it in g], rule_id="r")
        assert reflex_router.file_rule_options(rule, sub)[reflex_router.RULE_FILES_OPTION] == [it["path"] for _i, it in g]
        assert sub["file"].split("\n") == [Path(it["path"]).name for _i, it in g]


# --------------------------------------------------------------------------- #
# review 3: a sorting rule rehearses on a real file
# --------------------------------------------------------------------------- #
def test_a_sorting_rules_rehearse_before_any_file_arrived_says_so_and_runs_nothing(desk):
    """Review 3: a sorting rule's run sorts only the files whose arrival
    started it, so a rehearsal on the sample planned nothing and held no
    move, and its Keep it gave the move no kept OK: every live run then
    stopped to ask. Pressed before a file arrived, Rehearse says so and runs
    nothing; with a file it arrived on, it would rehearse on that file."""
    _app, p, client, ws, _planner = desk
    sorter = p.reflex.add(name="Intake sorter", source="file", match="", action="session", task_template=SORT_TASK,
                          agent_name="builder", workspace_root=str(ws), start={"path": str(ws)})
    res = client.post("/rehearsals", json={"kind": "rule", "id": sorter.id})
    assert res.status_code == 409, res.text
    words = res.json()["detail"]
    assert words == (reflex_router.SORT_SAMPLE_LEAD.format(name="Intake sorter")
                     + reflex_router.SORT_SAMPLE_AGAIN), words
    assert client.get("/rehearsals?kind=rule").json()["rehearsals"] == [], "nothing was run"
    nxt = p.reflex.add(name="Intake sorter 2", source="file", match="", action="session", task_template=SORT_TASK,
                       agent_name="builder", workspace_root=str(ws), start={"path": str(ws)}, mode="rehearse_next")
    res = client.post("/rehearsals", json={"kind": "rule", "id": nxt.id})
    assert res.status_code == 409 and res.json()["detail"].endswith(reflex_router.SORT_SAMPLE_NEXT), res.text
    # A file it arrived on, still there, or a rule that does not sort: no such refusal.
    arrived = file_context([str(_write(ws, "nw_feb.txt"))], rule_id=sorter.id)
    assert reflex_router.sort_sample_problem(sorter, arrived) == ""
    summary = SimpleNamespace(source="file", task_template="Summarize {path}", name="Summaries", mode="live")
    assert reflex_router.sort_sample_problem(summary, p.reflex_router.sample_for(sorter)) == ""
    assert reflex_router.sort_sample_problem(sorter, p.reflex_router.sample_for(sorter)) != ""


def test_a_sorting_rules_rehearse_on_a_file_already_sorted_says_so_runs_nothing_and_keeps_its_oks(desk):
    """Review 4: a rule's last signal is its rehearsal's sample, and its own
    live run then moves that file away. A rehearsal on it planned nothing and
    held no move, and its Keep it revoked the move's kept OK: every live run
    then stopped to ask. Pressed while none of the sample's files is still
    where it arrived, Rehearse says so and runs nothing; one still there is
    enough to rehearse on."""
    _app, p, client, ws, _planner = desk
    sorter = p.reflex.add(name="Intake sorter", source="file", match="", action="session", task_template=SORT_TASK,
                          agent_name="builder", workspace_root=str(ws), start={"path": str(ws)})
    ok = p.grants.create("rule", sorter.id, "files_move", "", L.ok_label("files_move", "move"),
                         created_by=L.GRANT_BY)
    # Its last signal: a file its live run then sorted into a folder.
    sorted_away = _write(ws, "nw_feb.txt")
    p.reflex_router._remember([sorter], file_context([str(sorted_away)], rule_id=sorter.id))  # noqa: SLF001
    (ws / "Money" / "Northwind").mkdir(parents=True)
    sorted_away.rename(ws / "Money" / "Northwind" / "nw_feb.txt")

    res = client.post("/rehearsals", json={"kind": "rule", "id": sorter.id})
    assert res.status_code == 409, res.text
    assert res.json()["detail"] == (reflex_router.SORT_SAMPLE_GONE_ONE.format(name="Intake sorter")
                                    + reflex_router.SORT_SAMPLE_AGAIN), res.text
    assert client.get("/rehearsals?kind=rule").json()["rehearsals"] == [], "nothing was run"
    assert p.grants.get(ok.id).revoked_at is None, "the move's kept OK stays"

    # Several files, every one gone: said for several; one still there: rehearsed on.
    gone = [str(ws / "hb_feb.txt"), str(ws / "cp_feb.txt")]
    assert reflex_router.sort_sample_problem(sorter, file_context(gone, rule_id=sorter.id)) == (
        reflex_router.SORT_SAMPLE_GONE_MANY.format(name="Intake sorter") + reflex_router.SORT_SAMPLE_AGAIN)
    _write(ws, "cp_feb.txt")
    assert reflex_router.sort_sample_problem(sorter, file_context(gone, rule_id=sorter.id)) == ""
    # A folder where a file was is not a file to rehearse on.
    (ws / "hb_feb.txt").mkdir()
    assert reflex_router.sort_sample_problem(sorter, file_context(gone[:1], rule_id=sorter.id)) != ""
