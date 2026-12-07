"""12-b (build-out plan R4.5): follow coding work started from the phone, and stop it.

``/code`` alone lists what THIS sender started from the phone today (or is
still waiting or running), numbered, read from the records and masked as the
night summary's phone line: a Local only piece of work's words and branch are
left out. "stop 1" stops row 1 of THAT list through the Tonight list's own
Cancel (``routes/night.cancel_night_task``): one still waiting never starts,
a running one's turn is stopped. The numbers mean the rows the list showed,
never a row that moved since; with no fresh list "stop 1" is plain chat; a
number not on it, an ended piece of work, a stranger and another sender's
work stop nothing. The phone chat's ``code_list`` reads the same list and
keeps the same numbers.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from iron_jarvis.comm.prompts import PendingPromptStore
from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.harness import phone_code as PC
from iron_jarvis.harness.night import NightTaskRecord
from iron_jarvis.providers.failure_words import phone_surface
from iron_jarvis.settings.records_build import CodeListTool
from tests._fakes.phone_code import ME, rig, text
from tests._fakes.phone_files import run

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

STRANGER = 999
OTHER = 555
_IDS = itertools.count(300)
#: Split so no secret-shaped literal sits in the file (the repository is public).
GITHUB_SHAPE = "ghp" + "_" + "x1Y2" * 10


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    # Today at 15:00 by the night shift's clock: the night window is closed.
    today = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(N, "CLOCK", lambda: today)
    monkeypatch.setattr(PC, "_LISTS", {})
    poll, fake = rig(app.state.platform)
    return app, poll, fake


def _phone_task(engine, folder: str, words: str, *, sender: int = ME, state: str = N.QUEUED,
                thread: str = "", branch: str = "", days_ago: int = 0, **kw) -> dict:
    report = {"channel": "tg", "sender_id": str(sender), "thread_id": "", "reply_to": str(sender),
              "name": Path(folder.replace("\\", "/")).name}
    task = N.add_task(engine, folder=folder, words=words, start_now=True, asked_from="comm:tg",
                      report_json=json.dumps(report), **kw)
    with session_scope(engine) as db:
        row = db.get(NightTaskRecord, task["id"])
        row.state, row.thread_id, row.branch = state, thread, branch
        if days_ago:
            row.created_at = row.created_at - timedelta(days=days_ago)
        if state in N.ENDED:
            row.ended_at = row.created_at
        db.add(row)
        db.commit()
    return N.get_task(engine, task["id"])


def _say(poll, fake, words: str, sender: int = ME) -> dict:
    fake.updates = [text(next(_IDS), words, sender=sender)]
    return run(poll)[0]


def test_code_lists_what_you_started_from_the_phone_today_numbered_and_nothing_else(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    still = _phone_task(engine, "C:\\work\\old", "finish the old migration", state=N.RUNNING,
                        thread="t-old", branch="ij/finish-the-old-migration", days_ago=1)
    _phone_task(engine, "C:\\work\\old", "an ended one from yesterday", state=N.DONE, days_ago=1)
    waiting = _phone_task(engine, "C:\\work\\projA", "add hello.py")
    running = _phone_task(engine, "C:\\work\\projB", "fix the footer", state=N.RUNNING, thread="t-b",
                          branch="ij/fix-the-footer")
    _phone_task(engine, "C:\\work\\projC", "someone else's work", sender=OTHER)
    N.add_task(engine, folder="C:\\work\\projD", words="from the Tonight list")
    res = _say(poll, fake, "/code")
    assert res["status"] == "code_list", res
    assert fake.texts[-1] == "Iron Jarvis: " + "\n".join([
        PC.LIST_HEAD,
        "1. Running in old (branch ij/finish-the-old-migration): finish the old migration.",
        "2. Waiting to start in projA: add hello.py.",
        "3. Running in projB (branch ij/fix-the-footer): fix the footer.",
        PC.LIST_HOW,
    ])
    who = PC.Asking(channel="tg", sender_id=str(ME))
    assert PC.listed(who) == [still["id"], waiting["id"], running["id"]]
    assert "someone else's work" not in fake.texts[-1] and "Tonight list" not in fake.texts[-1]


def test_an_ended_piece_of_work_says_how_it_ended_from_its_record(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    done = _phone_task(engine, "C:\\work\\projA", "add hello.py", state=N.DONE, thread="t-a",
                       branch="ij/add-hello-py")
    stopped = _phone_task(engine, "C:\\work\\projB", "fix the footer", state=N.STOPPED, thread="t-b",
                          branch="ij/fix-the-footer")
    facts = {"tests": "passed", "files": 2, "commit": {"sha": "abc1234def", "subject": "x"}}
    with session_scope(engine) as db:
        for tid, morning, notes in ((done["id"], facts, []),
                                    (stopped["id"], {"files": 1, "commit": facts["commit"]},
                                     [{"kind": "stopped", "text": N.CANCELLED_RUNNING, "at": None}])):
            row = db.get(NightTaskRecord, tid)
            row.morning_json, row.notes_json = json.dumps(morning), json.dumps(notes)
            db.add(row)
        db.commit()
    _say(poll, fake, "/code")
    rows = fake.texts[-1].splitlines()
    assert rows[1] == "1. Done in projA (branch ij/add-hello-py): add hello.py; tests passed; 2 files changed."
    assert rows[2] == ("2. Stopped in projB (branch ij/fix-the-footer): fix the footer; You stopped it; "
                       "1 file changed; its work so far is committed.")


def test_a_local_only_piece_of_work_is_listed_without_its_words_or_branch_and_secrets_are_masked(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    _phone_task(engine, "C:\\work\\projA", "rename the client folders", state=N.RUNNING, thread="t-a",
                branch="ij/rename-the-client-folders", local_only=True)
    _phone_task(engine, "C:\\work\\projB", f"use the token {GITHUB_SHAPE} to fix the deploy")
    _say(poll, fake, "/code")
    said = fake.texts[-1]
    assert f"1. Running in projA: {M.LOCAL_ONLY_LINE}." in said
    assert "rename the client folders" not in said and "ij/rename" not in said
    assert GITHUB_SHAPE not in said and "2. Waiting to start in projB: use the token" in said


def test_with_nothing_started_today_code_still_says_how(desk):
    app, poll, fake = desk
    _phone_task(app.state.platform.engine, "C:\\work\\projA", "an old one", state=N.DONE, days_ago=2)
    res = _say(poll, fake, "/code")
    assert res["status"] == "code_usage"
    assert fake.texts[-1].startswith(f"Iron Jarvis: {PC.USAGE}")


def test_stop_1_stops_a_waiting_one_through_the_tonight_lists_cancel_and_it_never_starts(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    one = _phone_task(engine, "C:\\work\\projA", "add hello.py")
    two = _phone_task(engine, "C:\\work\\projB", "fix the footer")
    _say(poll, fake, "/code")
    res = _say(poll, fake, "stop 1")
    assert res["status"] == "code_stopped", res
    assert fake.texts[-1] == "Iron Jarvis: " + PC.STOPPED_QUEUED.format(name="projA")
    stopped = N.get_task(engine, one["id"])
    assert stopped["state"] == N.STOPPED
    assert [n["text"] for n in stopped["notes"]] == [N.CANCELLED_BEFORE]  # the Cancel's own note
    assert N.get_task(engine, two["id"])["state"] == N.QUEUED


def test_stop_1_stops_a_running_ones_turn_as_the_tonight_lists_cancel_does(desk, monkeypatch):
    from iron_jarvis.core import turns as T
    from iron_jarvis.daemon.routes import build as build_routes

    app, poll, fake = desk
    engine = app.state.platform.engine
    task = _phone_task(engine, "C:\\work\\projA", "add hello.py", state=N.RUNNING, thread="t-a",
                       branch="ij/add-hello-py")
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(build_routes, "_running_turn", lambda d, thread: "turn-a" if thread == "t-a" else "")
    monkeypatch.setattr(T.TURNS, "stop", lambda turn_id, by=None: stopped.append((turn_id, by)) or True)
    _say(poll, fake, "/code")
    res = _say(poll, fake, "Stop 1")
    assert res["status"] == "code_stopped", res
    assert fake.texts[-1] == "Iron Jarvis: " + PC.STOPPING.format(name="projA")
    assert stopped == [("turn-a", T.STOP_BY_YOU)]  # the user's own stop, never a time limit
    assert N.has_note(N.get_task(engine, task["id"]), "stopped")


def test_the_numbers_mean_the_rows_the_list_showed_never_a_row_that_moved(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    one = _phone_task(engine, "C:\\work\\projA", "add hello.py")
    two = _phone_task(engine, "C:\\work\\projB", "fix the footer")
    _say(poll, fake, "/code")
    # Row 1 is removed on the PC: a fresh list would show projB as 1.
    N.remove_task(engine, one["id"])
    res = _say(poll, fake, "stop 1")
    assert res["status"] == "code_stop_refused", res
    assert fake.texts[-1] == "Iron Jarvis: " + PC.NO_SUCH_NUMBER.format(n=1)
    assert N.get_task(engine, two["id"])["state"] == N.QUEUED


def test_without_a_fresh_list_stop_1_is_plain_chat_and_stops_nothing(desk, monkeypatch):
    app, poll, fake = desk
    engine = app.state.platform.engine
    task = _phone_task(engine, "C:\\work\\projA", "add hello.py")
    assert _say(poll, fake, "stop 1")["status"] == "chat"
    res = _say(poll, fake, "/code stop 1")
    assert res["status"] == "code_stop_refused" and fake.texts[-1] == f"Iron Jarvis: {PC.LIST_FIRST}"
    # A list an hour old no longer answers by number.
    clock = [1000.0]
    monkeypatch.setattr(PC, "LIST_CLOCK", lambda: clock[0])
    _say(poll, fake, "/code")
    clock[0] += PC.LIST_TTL_S + 1
    assert _say(poll, fake, "stop 1")["status"] == "chat"
    assert N.get_task(engine, task["id"])["state"] == N.QUEUED


def test_a_number_not_on_the_list_and_an_ended_one_stop_nothing(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    _phone_task(engine, "C:\\work\\projA", "add hello.py", state=N.DONE, thread="t-a")
    waiting = _phone_task(engine, "C:\\work\\projB", "fix the footer")
    _say(poll, fake, "/code")
    res = _say(poll, fake, "stop 3")
    assert res["status"] == "code_stop_refused" and fake.texts[-1] == "Iron Jarvis: " + PC.NO_SUCH_NUMBER.format(n=3)
    res = _say(poll, fake, "/code stop 1")
    assert res["status"] == "code_stop_refused"
    assert fake.texts[-1] == "Iron Jarvis: " + PC.STOP_ENDED.format(name="projA", state="done")
    assert N.get_task(engine, waiting["id"])["state"] == N.QUEUED


def test_a_stranger_can_neither_list_nor_stop_and_another_senders_numbers_are_their_own(desk):
    app, poll, fake = desk
    engine = app.state.platform.engine
    task = _phone_task(engine, "C:\\work\\projA", "add hello.py")
    _say(poll, fake, "/code")
    assert _say(poll, fake, "/code", sender=STRANGER)["status"] == "unauthorized"
    assert _say(poll, fake, "stop 1", sender=STRANGER)["status"] == "unauthorized"
    assert N.get_task(engine, task["id"])["state"] == N.QUEUED
    # Another sender of the same destination has no list of ME's work.
    assert not PC.has_list("tg", OTHER) and PC.has_list("tg", ME)


def test_the_phone_chats_code_list_reads_the_same_list_and_keeps_its_numbers(desk):
    app, poll, fake = desk
    platform = app.state.platform
    task = _phone_task(platform.engine, "C:\\work\\projA", "add hello.py")
    tool = CodeListTool(platform)
    # Off the phone (no sender the door proved) it says so and lists nothing.
    off = asyncio.run(tool.execute({}, None))
    assert not off.ok and off.error == PC.NOT_ON_PHONE
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine))

    async def go():
        token = PC.set_asking(who)
        try:
            with phone_surface():
                return await tool.execute({}, None)
        finally:
            PC.reset_asking(token)

    out = asyncio.run(go())
    assert out.ok and out.output == PC.list_words(PC.list_mine(platform.engine, who))
    # The user's own "stop 1" then means the row the tool showed.
    assert _say(poll, fake, "stop 1")["status"] == "code_stopped"
    assert N.get_task(platform.engine, task["id"])["state"] == N.STOPPED


def test_help_lists_the_list_stop_and_carry_on():
    from iron_jarvis.reflex.commands import _HELP

    assert "/code — the coding work you started from your phone today, numbered" in _HELP
    assert "stop 1 stops it" in _HELP and "/code 1: <what to do next>" in _HELP
