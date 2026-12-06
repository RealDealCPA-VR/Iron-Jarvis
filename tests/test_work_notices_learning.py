"""Next leaps 03-d (build-out plan R5.2, idea 03 "Jarvis notices things about
your real work"): it learns which kinds you want
(``motivation/notice_learning``; ``docs/next-leaps/01-comes-to-you-and-scroll-back.md``,
phase 03-d).

Done when: the third No in a row for one kind carries "Stop suggesting this
kind?" exactly once. Kinds you say Yes to come first. Improvements lists the
kinds you stopped, each with Suggest again. The counts are on
``GET /autonomy/metrics``. Everything is computed from the suggestions' own
rows: no model, nothing sent.

Made-up names and folders only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import select

import iron_jarvis.sentinels.models  # noqa: F401 — the watcher table, before init_db
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.motivation import notice_learning as L
from iron_jarvis.motivation import notice_phone as NP
from iron_jarvis.motivation import notices as N
from iron_jarvis.motivation.models import ProposalRecord

ASK = "Stop suggesting this kind?"


class _NoModel:
    """A router that refuses every use: nothing here may reach a model."""

    def __getattr__(self, name):
        raise AssertionError(f"learning which kinds you want used the router ({name})")


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.router = _NoModel()
    return SimpleNamespace(app=app, client=TestClient(app), platform=p, engine=p.engine, tmp=tmp_path,
                           folder=str(tmp_path / "Work" / "Garden"))


def _row(desk, kind: str, status: str = "pending", *, decided_days_ago: "float | None" = None,
         created_days_ago: float = 10.0, folder: str = "", how: str = "chat", title: str = "") -> str:
    """One suggestion row from the record, as the mint door leaves it."""
    now = utcnow()
    with session_scope(desk.engine) as db:
        rec = ProposalRecord(
            title=title or f"A {kind} suggestion", source="notice", kind=kind,
            subject_key=f"test:{uuid.uuid4().hex}", folder=folder, status=status, risk="low",
            action_json=json.dumps({"agent_type": "builder", "task": "look", "how": how}),
            created_at=now - timedelta(days=created_days_ago),
            decided_at=None if decided_days_ago is None else now - timedelta(days=decided_days_ago),
        )
        db.add(rec)
        db.commit()
        return rec.id


def _history(desk, kind: str, answers: str) -> None:
    """Answers on record, oldest first: ``Y`` a Yes, ``N`` a No, ``W`` a
    suggestion Iron Jarvis withdrew (not an answer)."""
    status = {"Y": "approved", "N": "rejected", "W": "withdrawn"}
    for n, a in enumerate(answers):
        _row(desk, kind, status[a], decided_days_ago=9.0 - n * 0.1)


def _no(desk, pid: str, **body):
    return desk.client.post(f"/proposals/{pid}/reject", json=body or None)


def _status(desk, pid: str) -> str:
    with session_scope(desk.engine) as db:
        return db.get(ProposalRecord, pid).status


# ---- the question: the third No in a row, exactly once -------------------------
def test_the_third_no_in_a_row_carries_the_question_exactly_once(desk):
    first, second, third, fourth = (_row(desk, "stalled_work") for _ in range(4))
    assert "ask_stop" not in _no(desk, first).json()
    assert "ask_stop" not in _no(desk, second).json()
    res = _no(desk, third)
    assert res.status_code == 200, res.text
    ask = res.json()["ask_stop"]
    assert ask["question"] == ASK
    assert ask["why"] == "That is your third No in a row to work that did not finish."
    assert ask["kind"] == "stalled_work"
    assert ask["stop"] == {"label": "Stop suggesting this kind", "method": "POST",
                           "path": "/notices/kinds/stalled_work/stop", "body": {},
                           "note": "Iron Jarvis won't suggest work that did not finish again. "
                                   "Turn them back on in Settings › Automation.",
                           "confirm": False, "blocked": ""}
    assert ask["keep"] == {"label": "Keep suggesting"}
    # The same No pressed again changes nothing and asks nothing.
    again = _no(desk, third)
    assert again.status_code == 409 and "ask_stop" not in again.text
    assert again.json()["detail"] == L.ALREADY_ANSWERED
    # The fourth No in the same run asks nothing.
    assert "ask_stop" not in _no(desk, fourth).json()
    # Nothing was switched off by the question itself.
    assert desk.platform.config.notice_stalled_work is True


def test_a_yes_starts_the_count_again(desk):
    _history(desk, "open_item", "NNY")
    a, b, c = (_row(desk, "open_item") for _ in range(3))
    assert "ask_stop" not in _no(desk, a).json()
    assert "ask_stop" not in _no(desk, b).json()
    assert _no(desk, c).json()["ask_stop"]["kind"] == "open_item"


def test_turning_a_kind_back_on_does_not_restart_the_count(desk):
    """Asked once per run: Stop, then Suggest again, then a No counts on
    (fourth) and asks nothing; only a Yes starts the count over."""
    _history(desk, "stalled_work", "NNN")
    assert desk.client.post("/notices/kinds/stalled_work/stop").status_code == 200
    assert desk.client.post("/notices/kinds/stalled_work/on").status_code == 200
    assert desk.platform.config.notice_stalled_work is True
    res = _no(desk, _row(desk, "stalled_work"))
    assert res.status_code == 200 and "ask_stop" not in res.json()


def test_a_withdrawn_suggestion_is_not_an_answer(desk):
    _history(desk, "open_item", "NWN")
    assert _no(desk, _row(desk, "open_item")).json()["ask_stop"]["kind"] == "open_item"


def test_each_kind_counts_its_own_run(desk):
    _history(desk, "open_item", "N")
    _history(desk, "stalled_work", "NN")
    # A No to an open item after Nos to other kinds is only its second.
    assert "ask_stop" not in _no(desk, _row(desk, "open_item")).json()
    assert _no(desk, _row(desk, "stalled_work")).json()["ask_stop"]["kind"] == "stalled_work"


def test_a_yes_to_work_that_starts_counts_when_it_is_pressed(desk):
    """A Yes that starts a run (watcher files) is an answer at the moment it
    is pressed: the claim stamps ``decided_at`` (an old suggestion's Yes is
    not counted as if it were given when the suggestion was made)."""
    _history(desk, "new_files", "NN")
    old = _row(desk, "new_files", how="run", created_days_ago=20)
    eng = desk.platform.intent
    assert eng._claim_for_execution(old) is True
    with session_scope(desk.engine) as db:
        assert db.get(ProposalRecord, old).decided_at is not None
    assert "ask_stop" not in _no(desk, _row(desk, "new_files")).json()
    # A Yes that could not start is no answer: the stamp goes with it.
    eng._reset_proposal_status(old, "pending")
    with session_scope(desk.engine) as db:
        assert db.get(ProposalRecord, old).decided_at is None


def test_a_yes_left_starting_by_a_crash_is_no_answer_after_the_restart(desk):
    """A crash between the claim and the booking leaves the row "executing";
    the restart puts it back to waiting, and its stamp goes with it (a later
    Yes stamps its own time, so its place in the kind's run is right)."""
    pid = _row(desk, "new_files", how="run", created_days_ago=20)
    eng = desk.platform.intent
    assert eng._claim_for_execution(pid) is True
    assert eng.reconcile_executing_proposals() == 1
    with session_scope(desk.engine) as db:
        row = db.get(ProposalRecord, pid)
        assert (row.status, row.decided_at) == ("pending", None)


def test_stop_never_asks_and_a_kind_that_is_off_is_never_asked_about(desk):
    _history(desk, "stalled_work", "NN")
    # The writer itself never asks for a Stop (not only the route's answer).
    got = L.answer_no(desk.platform, _row(desk, "stalled_work"), stop=True)
    assert got is not None and got.changed and got.ask == ""
    _history(desk, "stalled_work", "Y")
    _history(desk, "stalled_work", "NN")
    res = _no(desk, _row(desk, "stalled_work"), stop_kind=True).json()
    assert "ask_stop" not in res and res["stopped_kind"] == "stalled_work"
    _history(desk, "open_item", "NN")
    desk.platform.config.notice_open_items = False
    assert "ask_stop" not in _no(desk, _row(desk, "open_item")).json()


def test_a_no_never_writes_over_an_answer(desk):
    """An answered suggestion keeps its answer: a late No (another window,
    the line under an old reply) is refused, as a second Yes is."""
    yes = _row(desk, "open_item", "approved", decided_days_ago=1)
    res = _no(desk, yes)
    # In plain words: never the row's status ("proposal is already approved").
    assert res.status_code == 409
    assert res.json()["detail"] == "That suggestion was already answered, so nothing changed."
    assert "proposal" not in res.text and "approved" not in res.text
    assert _status(desk, yes) == "approved"
    # A No on a No said already: the same sentence, nothing written over.
    no = _row(desk, "open_item", "rejected", decided_days_ago=1)
    assert _no(desk, no).json()["detail"] == L.ALREADY_ANSWERED
    # A suggestion Iron Jarvis withdrew still takes the owner's No.
    gone = _row(desk, "open_item", "withdrawn", decided_days_ago=1)
    assert _no(desk, gone).json()["status"] == "rejected"
    assert _status(desk, gone) == "rejected"
    # Other suggestions keep their own route's way.
    with session_scope(desk.engine) as db:
        other = ProposalRecord(title="Tidy the logs", source="deliberation", status="pending")
        db.add(other)
        db.commit()
        oid = other.id
    assert _no(desk, oid).json() == {"status": "rejected"}
    gone = _no(desk, "prop_000000000000")
    assert gone.status_code == 404
    assert gone.json()["detail"] == "That suggestion is no longer there, so nothing changed."
    # The Yes beside it says the same when the suggestion is gone.
    yes_gone = desk.client.post("/proposals/prop_000000000000/approve")
    assert yes_gone.status_code == 404 and yes_gone.json()["detail"] == L.NOT_THERE


def test_a_yes_landing_between_the_nos_read_and_its_write_keeps_the_yes(desk):
    """A Yes pressed on another door does not take the answer lock. When it
    lands after the No has read the row as "pending" and before the No
    writes, the No changes nothing (its write is ONE conditional UPDATE) and
    says "already answered", instead of writing "rejected" over the Yes."""
    _history(desk, "open_item", "NN")
    pid = _row(desk, "open_item")
    db_path = desk.engine.url.database
    landed: list[str] = []

    def yes_lands_first(conn, cursor, statement, params, context, executemany):
        if landed or not statement.lstrip().upper().startswith("UPDATE PROPOSALRECORD"):
            return
        landed.append(statement)
        other = sqlite3.connect(db_path, timeout=30)
        try:
            other.execute("UPDATE proposalrecord SET status = 'approved', decided_at = ? WHERE id = ?",
                          (utcnow().strftime("%Y-%m-%d %H:%M:%S.%f"), pid))
            other.commit()
        finally:
            other.close()

    event.listen(desk.engine, "before_cursor_execute", yes_lands_first)
    try:
        got = L.answer_no(desk.platform, pid)
    finally:
        event.remove(desk.engine, "before_cursor_execute", yes_lands_first)
    assert landed, "the No never wrote the row"
    assert _status(desk, pid) == "approved"
    assert got is not None and (got.changed, got.status, got.ask) == (False, "approved", "")
    # The route says it in plain words.
    assert _no(desk, pid).json()["detail"] == L.ALREADY_ANSWERED


def _press_two_at_once(desk, monkeypatch, first_pid: str, second_pid: str) -> dict[str, "L.NoAnswer"]:
    """Two Nos pressed at the same moment, ordered by EVENTS, never by a
    wait (CLAUDE.md: time through events, never a sleep). The first press
    holds its count open until the second press has either reached the
    answer lock or (with no lock) read its row; then both finish."""
    real_count, real_scope, real_lock = L._ends_a_run_of, L.session_scope, L._ANSWER_LOCK
    counting, arrived = threading.Event(), threading.Event()
    seen: dict[str, bool] = {}

    class _Gate:
        """The answer lock, which says when the second press reaches it."""

        def __enter__(self):
            if threading.current_thread().name == "second":
                arrived.set()
            real_lock.acquire()
            return self

        def __exit__(self, *exc):
            real_lock.release()
            return False

    @contextlib.contextmanager
    def scope(engine):
        with real_scope(engine) as db:
            if threading.current_thread().name == "second":
                real_get = db.get

                def get(*a, **k):
                    out = real_get(*a, **k)
                    arrived.set()  # the second press has read its row
                    return out

                db.get = get
            yield db

    def held(db, kind, pid):
        if threading.current_thread().name == "first":
            counting.set()
            seen["second arrived"] = arrived.wait(30)
        return real_count(db, kind, pid)

    got: dict[str, L.NoAnswer] = {}

    def press(name: str, pid: str) -> None:
        got[name] = L.answer_no(desk.platform, pid)

    monkeypatch.setattr(L, "_ends_a_run_of", held)
    monkeypatch.setattr(L, "session_scope", scope)
    monkeypatch.setattr(L, "_ANSWER_LOCK", _Gate())
    t1 = threading.Thread(target=press, args=("first", first_pid), name="first")
    t1.start()
    assert counting.wait(30)
    t2 = threading.Thread(target=press, args=("second", second_pid), name="second")
    t2.start()
    t1.join(60)
    t2.join(60)
    assert not t1.is_alive() and not t2.is_alive()
    assert seen == {"second arrived": True}, seen
    return got


def test_two_nos_at_once_ask_once(desk, monkeypatch):
    """Two Nos to two suggestions of one kind pressed at the same moment
    never both count themselves third (the lock, and SQLite's own write
    lock, keep the count with its write)."""
    _history(desk, "open_item", "NN")
    a, b = _row(desk, "open_item"), _row(desk, "open_item")
    got = _press_two_at_once(desk, monkeypatch, a, b)
    assert sorted(bool(g.ask) for g in got.values()) == [False, True], got
    assert {_status(desk, a), _status(desk, b)} == {"rejected"}


def test_the_same_no_pressed_twice_at_once_changes_once_and_asks_once(desk, monkeypatch):
    """The same No pressed twice at the same moment (two windows, the page
    and the phone): the status check, the write and the count are under ONE
    lock, and the write is ONE conditional UPDATE, so only one press changes
    the row and only one asks. Without both, both presses read "pending" and
    both ask."""
    _history(desk, "open_item", "NN")
    pid = _row(desk, "open_item")
    got = _press_two_at_once(desk, monkeypatch, pid, pid)
    assert sorted(g.changed for g in got.values()) == [False, True], got
    assert sorted(bool(g.ask) for g in got.values()) == [False, True], got
    assert _status(desk, pid) == "rejected"


# ---- every door that says No hears the question --------------------------------
@pytest.mark.asyncio
async def test_chat_hears_the_question_once_and_how_to_stop(desk):
    _history(desk, "stalled_work", "NN")
    pid = _row(desk, "stalled_work", folder=desk.folder, created_days_ago=0.1)
    tool = desk.platform.registry.get("suggestion_answer")
    ctx = SimpleNamespace(session_id="chat", turn_id="t")
    out = await tool.execute({"id": f"noticed:{pid}", "answer": "decline"}, ctx)
    assert out.ok, out.error
    assert "That is your third No in a row to work that did not finish. Stop suggesting this kind?" in out.output
    assert "notice_stalled_work" in out.output
    assert out.data["ask_stop"] == {"kind": "stalled_work", "setting": "notice_stalled_work"}
    # A plain first No in chat says nothing more.
    first = _row(desk, "open_item", folder=desk.folder, created_days_ago=0.1)
    plain = await tool.execute({"id": f"noticed:{first}", "answer": "decline"}, ctx)
    assert plain.ok and ASK not in plain.output and "ask_stop" not in plain.data


@pytest.mark.asyncio
async def test_chat_says_an_answered_suggestion_in_plain_words(desk, monkeypatch):
    """Chat's No on a suggestion another window answered between the list
    and the press: the route's refusal, in plain words ("Not done: That
    suggestion was already answered ..."), never the row's status."""
    import iron_jarvis.inbox.tools as T

    pid = _row(desk, "open_item", folder=desk.folder, created_days_ago=0.1)
    real_wall = T.wall_noticed

    def answered_meanwhile(platform, items):
        real_wall(platform, items)
        with session_scope(desk.engine) as db:
            row = db.get(ProposalRecord, pid)
            row.status = "approved"
            db.add(row)
            db.commit()

    monkeypatch.setattr(T, "wall_noticed", answered_meanwhile)
    tool = desk.platform.registry.get("suggestion_answer")
    out = await tool.execute({"id": f"noticed:{pid}", "answer": "decline"},
                             SimpleNamespace(session_id="chat", turn_id="t"))
    assert not out.ok
    assert out.error == f"Not done: {L.ALREADY_ANSWERED}"
    assert _status(desk, pid) == "approved"


@pytest.mark.asyncio
async def test_a_two_way_destination_hears_the_question_after_its_third_no(desk):
    _history(desk, "stalled_work", "NN")
    pid = _row(desk, "stalled_work")
    status, detail, ask = await NP.answer_full(desk.app.state.d, pid, NP.NO)
    assert (status, detail, ask) == (200, "", "stalled_work")
    words = NP.answered_words(NP.NO, status, detail, "stalled_work", ask=ask)
    assert words == (f"{NP.SAID_NO} That is your third No in a row to work that did not finish. "
                     f"{ASK} Answer 3 on the next suggestion about work that did not finish, or turn them off "
                     "in Settings › Automation.")
    # Pressed again: already answered, no question.
    status, _detail, ask = await NP.answer_full(desk.app.state.d, pid, NP.NO)
    assert status == 409 and ask == ""
    assert NP.answered_words(NP.NO, 200, "", "stalled_work") == NP.SAID_NO


def test_the_questions_stop_turns_the_kind_off_with_undo(desk):
    from iron_jarvis.core.models import UndoJournal

    waiting = _row(desk, "stalled_work")
    res = desk.client.post("/notices/kinds/stalled_work/stop")
    assert res.status_code == 200, res.text
    assert res.json()["stopped_kind"] == "stalled_work"
    assert desk.platform.config.notice_stalled_work is False
    assert _status(desk, waiting) == "withdrawn"
    with session_scope(desk.engine) as db:
        undo = [json.loads(u.pre_inline) for u in db.exec(
            select(UndoJournal).where(UndoJournal.tool == "update_settings"))]
    assert {"notice_stalled_work": True} in [u["prior"] for u in undo], undo
    assert desk.client.post("/notices/kinds/nothing_like_it/stop").status_code == 404


# ---- the order: kinds you say Yes to come first --------------------------------
def test_kinds_you_say_yes_to_come_first_in_the_pass(desk, monkeypatch):
    _history(desk, "open_item", "NNY")
    _history(desk, "stalled_work", "YYN")
    found = [
        N.Candidate(kind="open_item", subject_key="test:open-1", folder=desk.folder,
                    title="“Order seeds” has been open for 9 days in Garden. Pick it up?"),
        N.Candidate(kind="stalled_work", subject_key="test:stalled-1", folder=desk.folder,
                    title="“Plan the beds” failed and was not picked up again. Look at it?"),
    ]
    monkeypatch.setattr(N, "candidates", lambda *a, **k: list(found))
    monkeypatch.setattr(N, "_refresh_record", lambda platform: None)
    desk.platform.config.notice_max_per_day = 1
    assert N.pass_once(desk.platform)["made"] == 1
    with session_scope(desk.engine) as db:
        made = [r.kind for r in db.exec(select(ProposalRecord).where(ProposalRecord.status == "pending"))]
    assert made == ["stalled_work"]


def test_kinds_you_say_yes_to_come_first_on_improvements(desk):
    _history(desk, "open_item", "NN")
    _history(desk, "stalled_work", "YY")
    newer = _row(desk, "open_item", created_days_ago=0.1)
    older = _row(desk, "stalled_work", created_days_ago=0.5)
    from iron_jarvis.inbox.collect import collect

    ids = [i["ref"] for i in collect(desk.app.state.d)["items"] if i["kind"] == "noticed"]
    assert ids == [older, newer]


def test_kinds_you_say_yes_to_come_first_under_a_reply(desk, monkeypatch):
    _history(desk, "open_item", "NN")
    _history(desk, "stalled_work", "YY")
    _row(desk, "open_item", folder=desk.folder, created_days_ago=2)
    liked = _row(desk, "stalled_work", folder=desk.folder, created_days_ago=1)
    monkeypatch.setattr(N, "_still_true", lambda *a, **k: True)
    line = N.line_for_turn(desk.platform, folder=desk.folder, thread_id="chat_test")
    assert line is not None and line["id"] == liked


def test_the_score_and_a_kind_never_answered(desk):
    assert L.score(0, 0) == 0.5
    assert L.score(3, 0) > L.score(1, 0) > L.score(0, 0) > L.score(0, 1)
    _history(desk, "open_item", "YN")
    ranks = L.rank(desk.engine)
    assert ranks == {"open_item": 0.5}
    # Answers older than LEARN_DAYS are forgotten by the order.
    _row(desk, "stalled_work", "approved", decided_days_ago=L.LEARN_DAYS + 5, created_days_ago=L.LEARN_DAYS + 6)
    assert "stalled_work" not in L.rank(desk.engine)


# ---- kinds you stopped, with Suggest again --------------------------------------
def test_kinds_you_stopped_are_listed_with_suggest_again_and_it_turns_one_back_on(desk):
    from iron_jarvis.core.models import UndoJournal
    from iron_jarvis.inbox.collect import collect

    assert collect(desk.app.state.d)["stopped_kinds"] == []
    desk.client.post("/notices/kinds/open_item/stop")
    got = collect(desk.app.state.d)
    assert got["stopped_kinds"] == [{
        "kind": "open_item", "about": "An open item that has waited", "setting": "notice_open_items",
        "again": {"label": "Suggest again", "method": "POST", "path": "/notices/kinds/open_item/on", "body": {},
                  "note": "Iron Jarvis will suggest these again: open items that have waited a while.", "confirm": False,
                  "blocked": ""},
    }]
    assert got["total"] == 0  # a stopped kind waits for nothing
    res = desk.client.post("/notices/kinds/open_item/on")
    assert res.status_code == 200, res.text
    assert res.json()["note"] == "Iron Jarvis will suggest these again: open items that have waited a while."
    assert desk.platform.config.notice_open_items is True
    assert collect(desk.app.state.d)["stopped_kinds"] == []
    with session_scope(desk.engine) as db:
        undo = [json.loads(u.pre_inline) for u in db.exec(
            select(UndoJournal).where(UndoJournal.tool == "update_settings"))]
    assert {"notice_open_items": False} in [u["prior"] for u in undo], undo
    assert desk.client.post("/notices/kinds/nothing_like_it/on").status_code == 404


def test_a_declined_mail_offer_is_never_offered_again_as_a_kind_you_stopped(desk):
    from iron_jarvis.inbox.collect import collect

    desk.client.post("/notices/mail/decline")
    assert desk.platform.config.notice_mail is False
    assert collect(desk.app.state.d)["stopped_kinds"] == []
    # Once mail made a suggestion and was then stopped, it is a kind you stopped.
    _row(desk, "no_reply", "rejected", decided_days_ago=1)
    (mail,) = collect(desk.app.state.d)["stopped_kinds"]
    assert mail["kind"] == "no_reply"
    assert mail["again"]["note"] == ("Iron Jarvis will suggest these again: mail that is waiting for a reply. "
                                     "It reads subjects and dates only, no message text.")


def test_with_every_suggestion_off_no_kind_is_listed(desk):
    from iron_jarvis.inbox.collect import collect

    desk.platform.config.notice_open_items = False
    desk.platform.config.notice_work = False
    assert collect(desk.app.state.d)["stopped_kinds"] == []
    # Suggest again pressed anyway says why none will come.
    note = desk.client.post("/notices/kinds/open_item/on").json()["note"]
    assert note == ("Iron Jarvis will suggest these again: open items that have waited a while. "
                    "Suggestions about your work are off in Settings › Automation, so none come until you "
                    "turn them on.")


@pytest.mark.asyncio
async def test_chat_lists_the_kinds_you_stopped(desk):
    desk.client.post("/notices/kinds/stalled_work/stop")
    tool = desk.platform.registry.get("suggestion_list")
    out = await tool.execute({}, SimpleNamespace(session_id="chat", turn_id="t"))
    assert out.ok, out.error
    assert ("Kinds you stopped: Work that did not finish (Suggest again = turn the setting "
            "notice_stalled_work on).") in out.output


# ---- the counts on GET /autonomy/metrics ----------------------------------------
def test_the_counts_are_on_the_metrics_route(desk):
    _row(desk, "open_item", "approved", decided_days_ago=1, created_days_ago=2)
    _row(desk, "open_item", "rejected", decided_days_ago=1, created_days_ago=2)
    _row(desk, "open_item", "rejected", decided_days_ago=1, created_days_ago=2)
    _row(desk, "open_item", "withdrawn", decided_days_ago=1, created_days_ago=2)
    _row(desk, "open_item", created_days_ago=1)
    _row(desk, "stalled_work", "rejected", decided_days_ago=40, created_days_ago=45)  # outside 30 days
    got = desk.client.get("/autonomy/metrics").json()["suggestions"]
    assert got["days"] == 30 and got["ask_after"] == 3
    by = {k["kind"]: k for k in got["kinds"]}
    assert set(by) == set(N.KINDS)
    assert {k: by["open_item"][k] for k in ("made", "yes", "no", "withdrawn", "waiting", "rate", "on")} == {
        "made": 5, "yes": 1, "no": 2, "withdrawn": 1, "waiting": 1, "rate": 0.333, "on": True}
    assert by["stalled_work"]["made"] == 0 and by["stalled_work"]["rate"] is None
    assert by["no_reply"]["on"] is False  # off until turned on


def test_counts_that_cannot_be_read_never_break_the_metrics_page(desk, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no table")

    monkeypatch.setattr(L, "metrics", boom)
    res = desk.client.get("/autonomy/metrics")
    assert res.status_code == 200 and res.json()["suggestions"] is None


def test_nothing_here_calls_a_model_or_sends(desk):
    """The router refuses every use (``_NoModel``): every test above ran
    without it. The module imports no channel and no provider."""
    import inspect

    src = inspect.getsource(L)
    for word in ("providers", "router", "comm.", "httpx", "requests"):
        assert word not in src.split('"""', 2)[2], word


def test_the_loop_pass_still_runs_without_answers(desk, monkeypatch):
    monkeypatch.setattr(N, "_refresh_record", lambda platform: None)
    assert asyncio.run(asyncio.to_thread(N.pass_once, desk.platform))["ran"] is True
