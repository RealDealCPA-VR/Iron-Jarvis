"""Idea 30-c: the result of an agent run is linked the same way as a reply.

The agent runtime gives each run ONE record of what it read
(``documents/sources.SourceTurn``: the run's chat as ``thread_id``, the run id
as ``turn_id``) in every step's tool context, so a read in a run writes its
figures' places exactly as a read in a chat reply does. When the run's line
comes home to its chat (``agents/chat_delivery.deliver_session_line``) and
when the page reads the run's result (``GET /sessions/{id}/result``,
``summary_linked``), its words are linked from THAT record
(``agents/outcome.linked_run_words``): a figure a run of the session read
links to its place, a link a model wrote is turned back into its words, and
no figure is called one with no record (what the model was given is not known
afterwards). The run's own summary stays plain words; a phone conversation
and a report line are left as words.

Driven on the REAL orchestrator and runtime (``create_app``'s own), the real
registry and ``read_document``, a scripted model, the real append and the
real route.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.agents import chat_delivery
from iron_jarvis.agents.outcome import linked_run_words
from iron_jarvis.agents.types import AgentDefinition
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, AgentType, ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import doc_links
from iron_jarvis.documents.source_store import SourceMark, write_marks
from iron_jarvis.documents.sources import Mark, SourceTurn
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter

FORGED = "src_ffffffffffffffff"
STATEMENT = "Pay statement for the year\nWages 48,210.00\nBonus 3,500.00\n"
DEFN = AgentDefinition(type=AgentType.BUILDER, system_prompt="t",
                       tools=["read_document", "write_document"])
FINAL = "Wages came to 48,210.00; the plan says 7,777.77."
_LINK = re.compile(r"\[([^\]]+)\]\(#source/([^)]+)\)")


@pytest.fixture()
def client(tmp_path):
    c = TestClient(create_app(str(tmp_path / "home")))
    yield c
    c.close()


def _thread(engine, **extra) -> str:
    rec = ChatThreadRecord(title="pay", messages_json=json.dumps(
        [{"role": "user", "content": "@builder sum up my pay", "at": "seed"}]), **extra)
    with session_scope(engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _messages(engine, tid) -> list:
    with session_scope(engine) as db:
        return json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")


def _statement(tmp_path: Path) -> Path:
    p = tmp_path / "in" / "statement.txt"
    p.parent.mkdir(exist_ok=True)
    p.write_text(STATEMENT, encoding="utf-8")
    return p


def _run(client, tmp_path, steps: list, *, tid: str = "") -> Session:
    p = client.app.state.platform
    orch = client.app.state.orchestrator
    script = [LLMResponse(tool_calls=s, finish_reason="tool_use") if isinstance(s, list)
              else LLMResponse(text=s, finish_reason="stop") for s in steps]
    p.providers.register("mock", lambda model=None: MockLLMAdapter(script=list(script)))

    async def go():
        s = await orch.create_session("sum up my pay", AgentType.BUILDER, provider="mock", model="mock-1",
                                      chat_thread_id=tid)
        return await asyncio.wait_for(orch.run_session(s.id, DEFN), timeout=60)

    done = asyncio.run(go())
    assert done.status is SessionStatus.COMPLETED, (done.status, done.summary)
    return done


def _read_call(stmt: Path) -> list:
    return [ToolCall(id="r1", name="read_document", arguments={"path": str(stmt)})]


def _marks_of(engine, run_id: str) -> list:
    with session_scope(engine) as db:
        return list(db.exec(select(SourceMark).where(SourceMark.turn_id == run_id)).all())


def _run_id(engine, sid: str) -> str:
    with session_scope(engine) as db:
        return db.exec(select(AgentRun.id).where(AgentRun.session_id == sid)).first()


# --------------------------------------------------------------------------- #
# the run's record, and its line in the chat
# --------------------------------------------------------------------------- #
def test_a_run_records_what_it_read_and_its_chat_line_links_it(client, tmp_path):
    p = client.app.state.platform
    tid = _thread(p.engine)
    stmt = _statement(tmp_path)
    s = _run(client, tmp_path, [_read_call(stmt), FINAL], tid=tid)
    run_id = _run_id(p.engine, s.id)
    rows = _marks_of(p.engine, run_id)
    # Written under the run (its id). Only the row its line links was given
    # the chat when the line landed; the rest keep none and go after two days.
    assert {(r.key, r.path, r.thread_id) for r in rows} >= {("48210", str(stmt), tid), ("3500", str(stmt), "")}
    wid = next(r.id for r in rows if r.key == "48210")
    line = _messages(p.engine, tid)[-1]
    assert line["sessionId"] == s.id
    # Linked from the record; the figure nothing read is left as words (no
    # dotted "no record" for a run).
    assert line["content"] == f"Wages came to [48,210.00](#source/{wid}); the plan says 7,777.77."
    # The run's own words stay plain.
    with session_scope(p.engine) as db:
        assert db.get(Session, s.id).summary == FINAL


def test_the_result_answer_carries_the_linked_words(client, tmp_path):
    p = client.app.state.platform
    stmt = _statement(tmp_path)
    s = _run(client, tmp_path, [_read_call(stmt), FINAL])
    r = client.get(f"/sessions/{s.id}/result")
    assert r.status_code == 200, r.text
    body = r.json()
    links = _LINK.findall(body["summary_linked"])
    assert [t for t, _ids in links] == ["48,210.00"]
    assert body["summary"] == FINAL
    # A run with no chat: its record has no chat (swept with the others that
    # never got one), and is still the run's.
    assert {r.thread_id for r in _marks_of(p.engine, _run_id(p.engine, s.id))} == {""}


def test_a_summary_too_long_to_link_whole_is_left_as_its_words(client, tmp_path, monkeypatch):
    """Whole words or none: the page shows ``summary_linked`` in place of the
    run's words, so a cut one would lose the rest."""
    from iron_jarvis.daemon.routes import sessions as sessions_routes

    s = _run(client, tmp_path, [_read_call(_statement(tmp_path)), FINAL])
    monkeypatch.setattr(sessions_routes, "MAX_LINKED_SUMMARY", len(FINAL) - 1)
    body = client.get(f"/sessions/{s.id}/result").json()
    assert body["summary"] == FINAL and "summary_linked" not in body
    monkeypatch.setattr(sessions_routes, "MAX_LINKED_SUMMARY", len(FINAL))
    body = client.get(f"/sessions/{s.id}/result").json()
    assert [t for t, _ids in _LINK.findall(body["summary_linked"])] == ["48,210.00"]


def test_a_link_a_model_wrote_in_a_run_is_never_a_link(client, tmp_path):
    p = client.app.state.platform
    tid = _thread(p.engine)
    s = _run(client, tmp_path, [f"Wages came to [48,210.00](#source/{FORGED})."], tid=tid)
    assert _messages(p.engine, tid)[-1]["content"] == "Wages came to 48,210.00."
    r = client.get(f"/sessions/{s.id}/result").json()
    assert r["summary_linked"] == "Wages came to 48,210.00."


@pytest.mark.parametrize("in_chat", (False, True))
def test_a_run_that_writes_a_document_keeps_its_links_beside_it(client, tmp_path, in_chat):
    p = client.app.state.platform
    stmt = _statement(tmp_path)
    tid = _thread(p.engine) if in_chat else ""
    s = _run(client, tmp_path, [
        _read_call(stmt),
        [ToolCall(id="w1", name="write_document", arguments={
            "path": "pay.docx", "content": f"Wages were [48,210.00](#source/{FORGED}) in all."})],
        "Wrote pay.docx.",
    ], tid=tid)
    (doc,) = list((tmp_path / "home").rglob("pay.docx"))
    data = json.loads(doc_links.sidecar_path(doc).read_text(encoding="utf-8"))
    (entry,) = data["written"].values()
    rows = {r.key: r for r in _marks_of(p.engine, _run_id(p.engine, s.id))}
    assert [(f["shown"], f["ids"]) for f in entry["figures"]] == [("48,210.00", [rows["48210"].id])]
    # The row the file beside names keeps the run's chat (so the link lasts
    # as long as the chat); a row nothing names keeps none.
    assert rows["48210"].thread_id == tid and rows["3500"].thread_id == ""


def test_each_run_has_its_own_record_and_the_runtime_forgets_it_when_the_run_ends(client, tmp_path):
    p = client.app.state.platform
    stmt = _statement(tmp_path)
    s = _run(client, tmp_path, [_read_call(stmt), FINAL])
    runtime = client.app.state.orchestrator.runtime
    assert s.id not in runtime._source_turns
    run_id = _run_id(p.engine, s.id)
    assert {r.turn_id for r in _marks_of(p.engine, run_id)} == {run_id}


# --------------------------------------------------------------------------- #
# where the words stay plain
# --------------------------------------------------------------------------- #
def _finished(engine, tid: str, summary: str, *, options: "dict | None" = None) -> Session:
    """A finished run's rows, and a record of 48,210.00 under its run, with
    no chat (as a run writes its rows)."""
    opts = {"chat_thread_id": tid, **(options or {})}
    with session_scope(engine) as db:
        db.add(Session(id="sess_pay", task="t", status=SessionStatus.COMPLETED, provider="mock",
                       summary=summary, options_json=json.dumps(opts)))
        db.add(AgentRun(id="run_pay", session_id="sess_pay"))
        db.commit()
    write_marks(engine, [Mark({"line": 2}, "48,210.00", "48210", "Wages 48,210.00")],
                path="statement.txt", kind="text", thread_id="", turn_id="run_pay")
    with session_scope(engine) as db:
        row = db.get(Session, "sess_pay")
        db.expunge(row)
        return row


def _chats_of(engine, turn_id: str) -> dict:
    with session_scope(engine) as db:
        return {r.key: r.thread_id for r in db.exec(select(SourceMark).where(SourceMark.turn_id == turn_id)).all()}


def test_the_linker_reads_only_this_sessions_runs(client):
    engine = client.app.state.platform.engine
    tid = _thread(engine)
    row = _finished(engine, tid, "Wages came to 48,210.00.")
    # Another run's record of the same value is never this run's.
    write_marks(engine, [Mark({"line": 9}, "3,500.00", "3500", "Bonus")], path="other.txt", kind="text",
                thread_id=tid, turn_id="run_other")
    linked = linked_run_words(engine, row, "Wages came to 48,210.00; bonus 3,500.00.")
    (link,) = _LINK.findall(linked)
    assert link[0] == "48,210.00"
    assert "[3,500.00]" not in linked


def test_a_phone_conversation_gets_the_words_without_links(client):
    """A phone conversation is written by the messaging store (the append
    refuses it), and the line made for it carries words only: no link of
    the record's and none a model wrote."""
    engine = client.app.state.platform.engine
    tid = _thread(engine, owner="daemon", comm_channel="slack")
    row = _finished(engine, tid, f"Wages came to [48,210.00](#source/{FORGED}).")
    line = chat_delivery.line_for_session(row, None, "")
    assert chat_delivery._linked_line(engine, row, tid, line)["content"] == "Wages came to 48,210.00."
    # The same words in a chat of the user's are linked from the record.
    mine = _thread(engine)
    linked = chat_delivery._linked_line(engine, row, mine, line)["content"]
    assert [t for t, _ids in _LINK.findall(linked)] == ["48,210.00"] and FORGED not in linked


def test_the_chat_page_line_is_linked_in_a_chat_of_the_user(client):
    engine = client.app.state.platform.engine
    tid = _thread(engine)
    row = _finished(engine, tid, "Wages came to 48,210.00.")
    assert chat_delivery.deliver_session_line(engine, row)["ok"] is True
    content = _messages(engine, tid)[-1]["content"]
    assert [t for t, _ids in _LINK.findall(content)] == ["48,210.00"]
    # The row the landed line links keeps the chat.
    assert _chats_of(engine, "run_pay") == {"48210": tid}


def test_a_reports_line_carries_words_only_and_keeps_no_row(client):
    """A schedule's or a goal's run reports into its chat (idea 39): the
    report is words only, a model's link turned back into its words, and
    no row of the run is given the chat (they go after two days)."""
    engine = client.app.state.platform.engine
    tid = _thread(engine)
    row = _finished(engine, tid, f"Wages came to [48,210.00](#source/{FORGED}).",
                    options={"report_from": {"kind": "run", "name": "pay", "id": "rep_pay"}})
    out = chat_delivery.deliver_session_line(engine, row)
    assert out["ok"] is True and out.get("appended") == 1, out
    last = _messages(engine, tid)[-1]
    assert last.get("reportFrom", {}).get("kind") == "run", last
    assert "Wages came to 48,210.00." in last["content"]
    assert "#source" not in last["content"] and FORGED not in last["content"]
    assert _chats_of(engine, "run_pay") == {"48210": ""}


def test_a_line_handed_to_a_coding_session_carries_words_only(client, monkeypatch):
    """The run a handed-over coding session started answers in that session
    (41-d), through its own writer: words only."""
    from iron_jarvis.agents import hand_over_code
    from iron_jarvis.daemon import chat_append

    engine = client.app.state.platform.engine
    tid = _thread(engine)
    row = _finished(engine, tid, f"Wages came to [48,210.00](#source/{FORGED}).")
    handed: list = []
    monkeypatch.setattr(chat_append, "append_to_chat_thread", lambda *a, **k: {
        "ok": False, "refused": True, "why": "a coding session", "appended": 0, "skipped": 0})
    monkeypatch.setattr(hand_over_code, "deliver_run_line", lambda e, s, t, line: handed.append(line) or True)
    assert chat_delivery.deliver_session_line(engine, row)["ok"] is True
    (line,) = handed
    assert "Wages came to 48,210.00." in line["content"]
    assert "#source" not in line["content"] and FORGED not in line["content"]
    assert _chats_of(engine, "run_pay") == {"48210": ""}


def test_a_runs_rows_nothing_links_go_after_two_days_and_the_linked_ones_stay(client):
    """G7: a run's rows keep no chat, so the next write sweeps them after
    two days; the rows its landed line links (and a calculation's inputs)
    keep the chat for as long as it lives."""
    from datetime import timedelta

    from sqlalchemy import update as sa_update

    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.documents.source_store import ORPHAN_DAYS, home_marks

    engine = client.app.state.platform.engine
    tid = _thread(engine)
    write_marks(engine, [Mark({"line": 3}, "3,500.00", "3500", "Bonus 3,500.00")],
                path="statement.txt", kind="text", turn_id="run_pay")
    (inp,) = write_marks(engine, [Mark({"line": 4}, "1,000.00", "1000", "Gift 1,000.00")],
                         path="statement.txt", kind="text", turn_id="run_pay")
    (calc,) = write_marks(engine, [Mark({"expression": "3500+1000", "inputs": [
        {"shown": "1,000.00", "ids": [inp["id"]]}]}, "4,500.00", "4500", "3500+1000 = 4,500.00", "", "calc")],
        path="", kind="calc", turn_id="run_pay")
    assert home_marks(engine, [calc["id"]], tid) == 2  # the calculation and its input
    with engine.begin() as conn:
        conn.execute(sa_update(SourceMark).values(created_at=utcnow() - timedelta(days=ORPHAN_DAYS + 1)))
    write_marks(engine, [Mark({"line": 1}, "9,999.00", "9999", "x")], path="other.txt", kind="text", turn_id="r2")
    assert _chats_of(engine, "run_pay") == {"4500": tid, "1000": tid}


def test_giving_a_chat_never_moves_a_row_that_has_one(client):
    """``home_marks`` gives a chat only to a row with none: a row already in
    chat A stays in A when a line in chat B links it too."""
    from iron_jarvis.documents.source_store import home_marks

    engine = client.app.state.platform.engine
    a, b = _thread(engine), _thread(engine)
    (in_a,) = write_marks(engine, [Mark({"line": 2}, "48,210.00", "48210", "Wages")], path="statement.txt",
                          kind="text", thread_id=a, turn_id="run_pay")
    (none,) = write_marks(engine, [Mark({"line": 3}, "3,500.00", "3500", "Bonus")], path="statement.txt",
                          kind="text", turn_id="run_pay")
    assert home_marks(engine, [in_a["id"], none["id"]], b) == 1
    assert _chats_of(engine, "run_pay") == {"48210": a, "3500": b}


def _page_line(words: str, sid: str = "sess_pay") -> dict:
    """The run's line as the chat page composes it (``finalize``)."""
    return {"role": "assistant", "content": words, "fromSession": sid}


def _age_and_sweep(engine) -> None:
    """Two days and more on, the next write sweeps the rows with no chat."""
    from datetime import timedelta

    from sqlalchemy import update as sa_update

    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.documents.source_store import ORPHAN_DAYS

    with engine.begin() as conn:
        conn.execute(sa_update(SourceMark).values(created_at=utcnow() - timedelta(days=ORPHAN_DAYS + 1)))
    write_marks(engine, [Mark({"line": 1}, "9,999.00", "9999", "x")], path="other.txt", kind="text", turn_id="r2")


def test_a_line_the_page_composed_keeps_what_it_links_when_the_chat_is_saved(client):
    """The page composes the run's line itself when Iron Jarvis's own line
    has not landed (``summary_linked``) and saves the chat: the rows its
    links name are given the chat by that save, so the links outlive the two
    days a row with no chat is kept, and Iron Jarvis's own line for the run
    is skipped after it (one line per run)."""
    engine = client.app.state.platform.engine
    tid = _thread(engine)
    row = _finished(engine, tid, "Wages came to 48,210.00.")
    linked = client.get("/sessions/sess_pay/result").json()["summary_linked"]
    assert [t for t, _ids in _LINK.findall(linked)] == ["48,210.00"]
    assert _chats_of(engine, "run_pay") == {"48210": ""}  # the read changed nothing
    r = client.put(f"/chat/threads/{tid}", json={"messages": _messages(engine, tid) + [_page_line(linked)]})
    assert r.status_code == 200, r.text
    assert _chats_of(engine, "run_pay") == {"48210": tid}
    out = chat_delivery.deliver_session_line(engine, row)
    assert (out.get("appended") or 0) == 0, out
    _age_and_sweep(engine)
    assert _chats_of(engine, "run_pay") == {"48210": tid}


def test_a_saved_line_gives_its_chat_only_to_its_own_runs_rows_and_only_in_its_own_chat(client):
    """A saved line names a session: only rows that session's runs wrote
    are given the chat (an id of another run's row in its words is not), and
    only when the run was asked in that chat (or in none)."""
    engine = client.app.state.platform.engine
    tid, other = _thread(engine), _thread(engine)
    _finished(engine, tid, "Wages came to 48,210.00.")
    (stray,) = write_marks(engine, [Mark({"line": 9}, "3,500.00", "3500", "Bonus")], path="other.txt",
                           kind="text", turn_id="run_other")
    linked = client.get("/sessions/sess_pay/result").json()["summary_linked"]
    words = f"{linked} Bonus [3,500.00](#source/{stray['id']})."
    # Saved in a chat the run was not asked in: no row is given that chat.
    r = client.put(f"/chat/threads/{other}", json={"messages": _messages(engine, other) + [_page_line(words)]})
    assert r.status_code == 200, r.text
    assert _chats_of(engine, "run_pay") == {"48210": ""} and _chats_of(engine, "run_other") == {"3500": ""}
    # Saved in its own chat: its own run's row only.
    r = client.put(f"/chat/threads/{tid}", json={"messages": _messages(engine, tid) + [_page_line(words)]})
    assert r.status_code == 200, r.text
    assert _chats_of(engine, "run_pay") == {"48210": tid} and _chats_of(engine, "run_other") == {"3500": ""}
    # A run asked in no chat: the chat that saves its line keeps its rows.
    with session_scope(engine) as db:
        db.add(Session(id="sess_free", task="t", status=SessionStatus.COMPLETED, provider="mock",
                       summary="Bonus 1,000.00.", options_json="{}"))
        db.add(AgentRun(id="run_free", session_id="sess_free"))
        db.commit()
    (free,) = write_marks(engine, [Mark({"line": 4}, "1,000.00", "1000", "Gift")], path="statement.txt",
                          kind="text", turn_id="run_free")
    r = client.put(f"/chat/threads/{other}", json={"messages": _messages(engine, other) + [
        _page_line(f"Bonus [1,000.00](#source/{free['id']}).", "sess_free")]})
    assert r.status_code == 200, r.text
    assert _chats_of(engine, "run_free") == {"1000": other}
