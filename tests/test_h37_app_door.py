"""H-37 parts B and C: the same door to another app (next leaps 44-a/44-c).

B. The owner turns an app's switch OFF while that app's check waits (up to
   40 s): nothing the task wrote goes back. The switch is read again AFTER
   the wait, just before anything is sent (the validator's probe p5 printed
   ``switch_now_on=False draft_text_sent=True``).
C. A task is linked to the ONE chat that asked for it: a later chat of the
   same app that names the task is not shown as "asked in" (probe p6).
"""

from __future__ import annotations

from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.mcpserver import app_work
from iron_jarvis.workmap import reported
from iron_jarvis.workmap.models import ReportedChat
from tests.test_next_leaps_44a_app_tasks import CLAUDE, _switch, scene  # noqa: F401 - `scene` is a fixture
from tests.test_next_leaps_44c_both import (  # noqa: F401 - `_not_scratch` is an autouse fixture
    DECIDED,
    _drafting,
    _entries,
    _not_scratch,
    _on,
    _plain,
    _record_chat,
    _seed_run,
)


# --------------------------------------------------------------------------- #
# B: the switch, read again after the wait
# --------------------------------------------------------------------------- #
def test_a_switch_turned_off_while_the_check_waits_sends_nothing(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    real_wait = app_work._wait
    turned: list[bool] = []

    async def owner_turns_it_off_during_the_wait(platform, row, s):
        got = await real_wait(platform, row, s)
        if app_work._status(got) in app_work._ENDED and not turned:
            assert _switch(scene, CLAUDE, False).status_code == 200
            turned.append(True)
        return got

    monkeypatch.setattr(app_work, "_wait", owner_turns_it_off_during_the_wait)
    _tid, text = _drafting(scene, folder)
    assert turned, "the switch went off during a wait"
    assert DECIDED not in text, text
    assert text == app_work.SWITCH_OFF.format(label="Claude desktop")


def test_a_switch_turned_off_while_the_answer_is_read_sends_nothing(scene, tmp_path, monkeypatch):
    """Even the time the wall takes to read the record is a wait: the switch
    is read once more after the answer is made."""
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    real_answer = app_work.answer_for

    def owner_turns_it_off_while_it_is_read(platform, row):
        got = real_answer(platform, row)
        platform.app_connections.set_tasks(CLAUDE, False)
        return got

    monkeypatch.setattr(app_work, "answer_for", owner_turns_it_off_while_it_is_read)
    _tid, text = _drafting(scene, folder)
    assert DECIDED not in text, text
    assert text == app_work.SWITCH_OFF.format(label="Claude desktop")


def test_the_control_with_the_switch_on_the_draft_goes_back(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    _tid, text = _drafting(scene, _plain(tmp_path))
    assert DECIDED in text


# --------------------------------------------------------------------------- #
# C: the chat that asked, only
# --------------------------------------------------------------------------- #
def _tasks_of(scene, title: str) -> list[str]:
    with session_scope(scene.engine) as db:
        row = [r for r in db.exec(select(ReportedChat)) if r.title == title][0]
        return reported.task_list(row.tasks_json)


def test_a_task_is_linked_to_the_one_chat_that_asked_for_it(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    run = _seed_run(scene, folder, origin="app:" + CLAUDE)
    first = _record_chat(scene, {"title": "The chat that asked", "chat_id": "c1", "folders": [str(folder)],
                                 "tasks": [run]})
    assert run in first and "Linked" in first
    later = _record_chat(scene, {"title": "A later chat that only looked", "chat_id": "c2",
                                 "folders": [str(folder)], "tasks": [run]})
    assert "Linked it to" not in later, later
    assert reported.ASKED_ELSEWHERE.format(ids=run, label="Claude desktop") in later
    assert _tasks_of(scene, "A later chat that only looked") == []
    shown = _entries(scene, folder)
    assert [x["title"] for x in shown[f"run:{run}"]["linked"]] == ["The chat that asked"]
    handed = [e["title"] for e in shown.values() if any(x["how"] == "handed" for x in e.get("linked") or [])]
    assert handed == ["The chat that asked"], "the later chat's row says it handed nothing"
    # The chat that asked reports again: still its own.
    again = _record_chat(scene, {"title": "The chat that asked", "chat_id": "c1", "tasks": [run]})
    assert "Linked it to" in again
    assert _tasks_of(scene, "The chat that asked") == [run]


def test_a_run_shows_only_the_first_chat_even_when_two_rows_name_it(scene, tmp_path, monkeypatch):
    """Rows written before H-37 may name one task from two chats: the run is
    shown beside the chat that named it FIRST only."""
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    run = _seed_run(scene, folder, origin="app:" + CLAUDE)
    _record_chat(scene, {"title": "The chat that asked", "chat_id": "c1", "folders": [str(folder)], "tasks": [run]})
    _record_chat(scene, {"title": "A later chat", "chat_id": "c2", "folders": [str(folder)]})
    with session_scope(scene.engine) as db:
        later = [r for r in db.exec(select(ReportedChat)) if r.title == "A later chat"][0]
        later.tasks_json = f'["{run}"]'
        db.add(later)
        db.commit()
    shown = _entries(scene, folder)
    assert [x["title"] for x in shown[f"run:{run}"]["linked"]] == ["The chat that asked"]
    handed = [e["title"] for e in shown.values() if any(x["how"] == "handed" for x in e.get("linked") or [])]
    assert handed == ["The chat that asked"], "the later chat's row says it handed nothing"
