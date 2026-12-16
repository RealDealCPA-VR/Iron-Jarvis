"""25-c review 12: the fact that Local only work ran in a Chat › Code session
outlives the rows it was learned from.

``board.local_only_held`` (THE one judgement every door of chat's merge,
board, Tonight's list, sealed room and pull request comments asks) judged a
session where a Local only card's night task ran by that task's row. These
tests list every way such a row, or the card's session, leaves the store,
and prove that afterwards the session is still judged Local only work:

* Remove on Tonight's list (``night.remove_task``, ``DELETE /build/night/{id}``)
* the automatic prune past ``night.MAX_TASKS`` (``night._prune_ended``)
* a door's drop of a task it just queued (``peers.code_door._drop``)
* the card's session deleted (``routes.chat.delete_thread``, the one delete
  ``DELETE /chat/threads/{id}``, ``DELETE /build/sessions/{id}`` and a
  council's clean-up call)
* the sessions archived (``routes.chat.archive_thread``)
* a restore from a backup taken after the row went
  (``maintenance.create_backup`` + ``extract_backup``)
* a row lost any other way, after the task started in its session (the mark
  written by ``night.set_session``)

and that ``night.forget_tasks`` is the only code that deletes a night
task's row.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlmodel import select

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import night as N

ROOT = Path(__file__).resolve().parents[1]

#: The sessions the world asks about, and the ones that hold Local only work.
ASKED = ["chat_origin", "chat_ran", "chat_again", "chat_carry", "chat_calm"]
HELD = {"chat_origin", "chat_ran", "chat_again", "chat_carry"}


def _ago(hours: float) -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)


@pytest.fixture()
def world(tmp_path):
    """A Local only session's card (``chat_origin``); a night task queued
    from it before it carried the mark that RAN in an ordinary session
    (``ran``, in ``chat_ran``), as a task from before this release (its row
    written directly: no mark); a task queued again from that one
    (``again``, in ``chat_again``); a queued Local only task carrying on an
    ordinary session (``carry``, ``chat_carry``); and an ordinary task in an
    ordinary session (``calm``, ``chat_calm``) that must stay ordinary."""
    home = tmp_path / ".ironjarvis"
    home.mkdir()
    engine = make_engine(home / "ironjarvis.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id="chat_origin", title="Plant the bulbs",
                                setup_json=json.dumps({"local_only": True})))
        for sid in ("chat_ran", "chat_again", "chat_carry", "chat_calm", "chat_plain"):
            db.add(ChatThreadRecord(id=sid, title=sid, setup_json=json.dumps({})))
        folder = str(tmp_path)
        rows = [
            N.NightTaskRecord(id="night_ran", folder=folder, words="Carry on with: Plant the bulbs", position=1,
                              state="done", thread_id="chat_ran", from_card="code:chat_origin",
                              started_at=_ago(4), ended_at=_ago(3.5)),
            N.NightTaskRecord(id="night_again", folder=folder, words="Again: Plant the bulbs", position=2,
                              state="done", thread_id="chat_again", from_card="night:night_ran",
                              started_at=_ago(3), ended_at=_ago(2.5)),
            N.NightTaskRecord(id="night_calm", folder=folder, words="Rake the leaves", position=3,
                              state="done", thread_id="chat_calm", from_card="code:chat_plain",
                              started_at=_ago(2), ended_at=_ago(1.5)),
            N.NightTaskRecord(id="night_carry", folder=folder, words="Water the ferns", position=4,
                              state="queued", continue_thread="chat_carry", local_only=True),
        ]
        for r in rows:
            db.add(r)
        db.commit()
    assert BD.local_only_sessions(engine, ASKED) == HELD
    with session_scope(engine) as db:
        assert db.exec(select(N.LocalOnlyWorkRecord)).all() == []  # the rows alone decide, before
    return {"engine": engine, "home": home, "tmp": tmp_path}


def _gone(engine, task_id: str) -> None:
    assert N.get_task(engine, task_id) is None, task_id


def _held_after(engine) -> None:
    assert BD.local_only_sessions(engine, ASKED) == HELD
    # A task queued from a session where Local only work ran, and one
    # queued again from a task that is gone, hold it too.
    assert BD.local_only_tasks(engine, [{"id": "x", "from_card": "code:chat_ran"},
                                        {"id": "y", "from_card": "night:night_ran"},
                                        {"id": "z", "from_card": "code:chat_calm"}]) == {"x", "y"}
    # The one door every reader of one session asks.
    with session_scope(engine) as db:
        ran = db.get(ChatThreadRecord, "chat_ran")
        calm = db.get(ChatThreadRecord, "chat_calm")
    assert BD.session_holds_local_only(engine, ran) is True
    assert BD.session_holds_local_only(engine, calm) is False


def test_remove_keeps_the_session_local_only(world):
    engine = world["engine"]
    N.remove_task(engine, "night_ran")
    _gone(engine, "night_ran")
    _held_after(engine)


def test_removing_an_ordinary_task_marks_nothing(world):
    engine = world["engine"]
    N.remove_task(engine, "night_calm")
    with session_scope(engine) as db:
        assert db.exec(select(N.LocalOnlyWorkRecord.id)).all() == []
    assert BD.local_only_sessions(engine, ASKED) == HELD


def test_the_prune_keeps_the_session_local_only(world):
    engine = world["engine"]
    folder = str(world["tmp"])
    with session_scope(engine) as db:
        for n in range(N.MAX_TASKS - 4):
            db.add(N.NightTaskRecord(id=f"night_fill{n:03d}", folder=folder, words=f"Fill {n}", position=10 + n,
                                     state="done", started_at=_ago(1), ended_at=_ago(1) + timedelta(seconds=n)))
        db.commit()
    with session_scope(engine) as db:
        assert len(db.exec(select(N.NightTaskRecord.id)).all()) == N.MAX_TASKS
    # A new task past the list's 200: the oldest ended ones go.
    N.add_task(engine, folder=folder, words="Mulch the beds")
    _gone(engine, "night_ran")
    _held_after(engine)


def test_a_doors_drop_keeps_the_session_local_only(world):
    from iron_jarvis.peers import code_door

    engine = world["engine"]
    assert code_door._drop(engine, "night_carry") is True  # noqa: SLF001
    _gone(engine, "night_carry")
    _held_after(engine)
    # It drops only a task still queued (one compare-and-delete).
    assert code_door._drop(engine, "night_ran") is False  # noqa: SLF001
    assert N.get_task(engine, "night_ran") is not None


def test_the_cards_session_deleted_keeps_the_sessions_local_only(world):
    from iron_jarvis.daemon.routes.chat import delete_thread

    engine = world["engine"]
    assert delete_thread(engine, "chat_origin") is True
    with session_scope(engine) as db:
        assert db.get(ChatThreadRecord, "chat_origin") is None
    _held_after(engine)
    # Remove after the card went: still held.
    N.remove_task(engine, "night_ran")
    _held_after(engine)
    # Deleting an ordinary session marks nothing.
    assert delete_thread(engine, "chat_plain") is True
    with session_scope(engine) as db:
        assert db.get(N.LocalOnlyWorkRecord, "session:chat_plain") is None


async def test_archived_sessions_stay_local_only(world):
    from iron_jarvis.daemon.routes.chat import archive_thread

    engine = world["engine"]
    for sid in ("chat_origin", "chat_ran", "chat_again", "chat_calm"):
        await archive_thread(engine, sid, False)
    with session_scope(engine) as db:
        assert db.get(ChatThreadRecord, "chat_ran").archived_at is not None
    _held_after(engine)
    N.remove_task(engine, "night_ran")
    _held_after(engine)


def test_a_backup_restored_after_the_remove_keeps_it(world):
    """A backup taken before the Remove holds the row; one taken after it
    holds the mark."""
    from iron_jarvis.maintenance import create_backup, extract_backup

    engine = world["engine"]
    before, _count = create_backup(world["home"], world["tmp"] / "out" / "before.tar.gz", engine=engine)
    N.remove_task(engine, "night_ran")
    after, _count = create_backup(world["home"], world["tmp"] / "out" / "after.tar.gz", engine=engine)
    for name, archive, row in (("before", before, True), ("after", after, False)):
        dest = world["tmp"] / f"restored-{name}"
        extract_backup(archive, dest)
        restored = make_engine(dest / ".ironjarvis" / "ironjarvis.db")
        init_db(restored)
        try:
            # Taken before the Remove: the row itself; after: the mark.
            assert (N.get_task(restored, "night_ran") is not None) is row, name
            _held_after(restored)
        finally:
            restored.dispose()


def test_a_task_that_starts_in_a_session_leaves_its_mark(world):
    """The mark is written as the task starts in its session
    (``night.set_session``), so even a row lost by a way that is not
    ``forget_tasks`` (here a raw delete) leaves the session Local only."""
    from sqlalchemy import delete

    engine = world["engine"]
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id="chat_started", title="chat_started", setup_json=json.dumps({})))
        db.commit()
    task = N.add_task(engine, folder=str(world["tmp"]), words="Prune the roses", from_card="code:chat_origin")
    N.set_session(engine, task["id"], thread_id="chat_started")
    calm = N.add_task(engine, folder=str(world["tmp"]), words="Sweep the path", from_card="code:chat_plain")
    N.set_session(engine, calm["id"], thread_id="chat_plain")
    with session_scope(engine) as db:
        db.exec(delete(N.NightTaskRecord).where(N.NightTaskRecord.id.in_([task["id"], calm["id"]])))
        db.commit()
    assert BD.local_only_sessions(engine, ["chat_started", "chat_plain"]) == {"chat_started"}


def test_the_marks_cannot_be_read_fails_closed(world, monkeypatch):
    engine = world["engine"]
    N.remove_task(engine, "night_ran")

    class Broken:
        id = property(lambda self: (_ for _ in ()).throw(RuntimeError("no marks table")))

    monkeypatch.setattr(N, "LocalOnlyWorkRecord", Broken())
    assert BD.local_only_sessions(engine, ["chat_calm", "chat_ran"]) == {"chat_calm", "chat_ran"}


def test_only_forget_tasks_deletes_a_night_tasks_row():
    """Every way a night task's row leaves the store goes through
    ``night.forget_tasks``: no other code deletes one."""
    found: list[str] = []
    for path in (ROOT / "src" / "iron_jarvis").rglob("*.py"):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for m in re.finditer(r"delete\(\s*(?:N\.)?NightTaskRecord\b", text):
            found.append(f"{path.name}:{text[:m.start()].count(chr(10)) + 1}")
    night = (ROOT / "src" / "iron_jarvis" / "harness" / "night.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    body = night[night.index("def forget_tasks("):night.index("\ndef ", night.index("def forget_tasks(") + 1)]
    inside = len(re.findall(r"delete\(\s*NightTaskRecord\b", body))
    assert inside == 1 and len(found) == 1, found
    # ``db.delete(`` in night.py: only inside forget_tasks.
    outside = night.replace(body, "")
    assert "db.delete(" not in outside
    assert "db.delete(r)" in body
