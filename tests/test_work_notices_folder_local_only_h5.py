"""H-5 (03-c's promise made true): a FOLDER suggestion ("2 new files in Garden
since you last worked there") carries the Local only of the work it comes
from, and every reader that tells it keeps it home.

* The folder's NEWEST work is not Local only, an OLDER piece of work in the
  same folder is: the row is Local only (``notices._folder_held_home``; the
  row once took the newest entry's switch alone).
* Such a row is never told to a chat turn whose model may leave this PC or
  network (``notices.line_for_turn``, ``suggestion_list``), never sent to a
  two-way destination (the phone) and its ``autonomy.proposed`` carries the
  bus's Local only stamp. A folder with no Local only work goes out as
  before (so each "never" here is not an empty harness).
* A row whose Local only cannot be read (NULL, as on a table the reconciler
  widened) is held as Local only by each of those readers (fail closed).

Real app factory, the real suggestion pass and work record, a stand-in
Telegram (never a real phone channel), no model.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text as sql
from sqlmodel import select

import iron_jarvis.sentinels.models  # noqa: F401 — the watcher table, before init_db
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import LOCAL_ONLY_KEY
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.inbox.collect import collect
from iron_jarvis.motivation import notice_phone as NP
from iron_jarvis.motivation import notices as N
from iron_jarvis.motivation.models import ProposalRecord
from iron_jarvis.providers import egress
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import WorkEntry
from tests._fakes.phone_back import FakeTelegramBack, telegram_back
from tests._fakes.phone_files import ME

pytestmark = pytest.mark.usefixtures("no_network")


class _NoModel:
    """Every model use is refused: noticing calls no model."""


@pytest.fixture
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.router = _NoModel()
    for name in list(p.notifier.channels()):
        p.notifier.remove_channel(name)
    fake = FakeTelegramBack([])
    p.notifier.add_channel("tg", telegram_back(fake))
    poll = app.state.inbound_poller
    poll.thread_store.resolve("tg", str(ME), "Val")  # the owner talks to Iron Jarvis there
    p.config.notice_to_destination = True  # the phone is ON: only Local only holds a row back
    s = SimpleNamespace(app=app, platform=p, engine=p.engine, home=p.config.home, tmp=tmp_path, fake=fake,
                        poll=poll, published=[])
    s.wm = work_map(s.engine, s.home)
    bus = p.event_bus
    real = bus.publish

    def spy(etype, payload=None, *a, **k):
        # Noted when it is CALLED (the payload as the bus is handed it).
        if str(etype) == "autonomy.proposed":
            s.published.append(dict(payload or {}))
        return real(etype, payload, *a, **k)

    bus.publish = spy  # type: ignore[assignment]
    return s


def _touch(path: str, *, hours_ago: float) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("x")
    t = time.time() - hours_ago * 3600
    os.utime(path, (t, t))


def _chat(s, title: str, folder: str, *, days_ago: float, local_only: bool = False) -> str:
    messages = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]
    when = utcnow() - timedelta(days=days_ago)
    setup = {"workspace_dir": folder, **({"local_only": True} if local_only else {})}
    with session_scope(s.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages), setup_json=json.dumps(setup),
                               updated_at=when, created_at=when)
        db.add(rec)
        db.commit()
        tid = rec.id
    s.wm.refresh(force=True)
    return tid


def _folder(s, name: str, *, older_local_only: bool) -> str:
    """A folder with two pieces of work: an OLDER one (Local only or not)
    and the NEWEST one, never Local only; files arrived after both."""
    folder = str(s.tmp / "Projects" / name)
    _touch(os.path.join(folder, "old-notes.txt"), hours_ago=24 * 9)
    _chat(s, f"Price the {name} job", folder, days_ago=6, local_only=older_local_only)
    _chat(s, f"Plan the {name} beds", folder, days_ago=3)
    _touch(os.path.join(folder, "soil-report.pdf"), hours_ago=5)
    return folder


def _rows(s) -> list[ProposalRecord]:
    with session_scope(s.engine) as db:
        return list(db.exec(select(ProposalRecord).where(ProposalRecord.source == "notice")
                            .where(ProposalRecord.kind == N.KIND_FILES).order_by(ProposalRecord.created_at)))


def _entries(s, folder: str) -> list[tuple[str, bool]]:
    from iron_jarvis.workmap import keys

    with session_scope(s.engine) as db:
        rows = db.exec(select(WorkEntry).where(WorkEntry.folder_key == keys.folder_key(folder))
                       .order_by(WorkEntry.updated_at)).all()
        return [(str(r.title), bool(r.local_only)) for r in rows]


async def _listed(s) -> str:
    tool = s.platform.registry.get("suggestion_list")
    out = await tool.execute({}, SimpleNamespace(session_id="chat", turn_id="t"))
    assert out.ok, out.error
    return out.output


def _noticed(s, pid: str) -> dict:
    got = collect(SimpleNamespace(platform=s.platform))
    (item,) = [i for i in got["items"] if i["kind"] == "noticed" and i["ref"] == pid]
    return item


async def _pass(s) -> None:
    """One suggestion pass OFF the event loop, as ``notices_loop`` runs it:
    its ``autonomy.proposed`` (and the phone handler) has run when it returns."""
    await asyncio.to_thread(N.pass_once, s.platform)


@pytest.mark.asyncio
async def test_a_folder_whose_older_work_is_local_only_gives_a_local_only_row_told_to_no_cloud_turn(
        desk, monkeypatch):
    garden = _folder(desk, "Garden", older_local_only=True)
    # The record really holds it so: the older entry Local only, the newest not.
    assert [lo for _t, lo in _entries(desk, garden)] == [True, False]
    await _pass(desk)
    (row,) = _rows(desk)
    assert row.folder == garden
    assert row.local_only is True, "the folder's older work is Local only: so is the row"
    # The bus: the notice carries the Local only stamp (no alert or webhook
    # carries its words), and the phone got nothing.
    (event,) = [e for e in desk.published if e.get("proposal_id") == row.id]
    assert event.get(LOCAL_ONLY_KEY) is True
    assert desk.fake.sent == []
    assert NP.send_one(desk.platform, row.id, store=desk.poll.prompt_store, notifier=desk.platform.notifier) == []
    assert desk.fake.sent == []
    # A chat turn whose model may leave this network: no line under the reply,
    # and the suggestion list names it without its words.
    assert N.line_for_turn(desk.platform, folder=garden, local_turn=False) is None
    monkeypatch.setattr(egress, "may_recall_local_only_chats", lambda: False)
    assert "Garden" not in await _listed(desk)
    assert _noticed(desk, row.id)["extra"]["local_only"] is True
    # A Local only turn (its model on this PC or network) is told it.
    monkeypatch.setattr(egress, "may_recall_local_only_chats", lambda: True)
    assert "Garden" in await _listed(desk)
    line = N.line_for_turn(desk.platform, folder=garden, local_turn=True)
    assert line is not None and line["id"] == row.id


@pytest.mark.asyncio
async def test_a_folder_with_no_local_only_work_goes_out_as_before(desk, monkeypatch):
    """The control: the same harness DOES tell a folder row with no Local only
    work (so each "never" above is not an empty pipe)."""
    pond = _folder(desk, "Pond", older_local_only=False)
    await _pass(desk)
    (row,) = _rows(desk)
    assert row.local_only is False
    (event,) = [e for e in desk.published if e.get("proposal_id") == row.id]
    assert LOCAL_ONLY_KEY not in event
    assert len(desk.fake.sent) == 1, "the phone gets a folder row with no Local only work"
    monkeypatch.setattr(egress, "may_recall_local_only_chats", lambda: False)
    assert "Pond" in await _listed(desk)
    line = N.line_for_turn(desk.platform, folder=pond, local_turn=False)
    assert line is not None and line["id"] == row.id


def _older_table(s) -> None:
    """The proposal table as an older database holds it: ``local_only`` added
    by the reconciler, so NULL is allowed (``core.db`` adds every missing
    column as nullable)."""
    with s.engine.begin() as conn:
        ddl = conn.execute(sql("SELECT sql FROM sqlite_master WHERE type='table' AND name='proposalrecord'")).scalar()
        assert ddl and "local_only BOOLEAN NOT NULL" in ddl, ddl
        conn.execute(sql("ALTER TABLE proposalrecord RENAME TO proposalrecord_h5_old"))
        conn.execute(sql(ddl.replace("local_only BOOLEAN NOT NULL", "local_only BOOLEAN")))
        conn.execute(sql("INSERT INTO proposalrecord SELECT * FROM proposalrecord_h5_old"))
        conn.execute(sql("DROP TABLE proposalrecord_h5_old"))


@pytest.mark.asyncio
async def test_a_row_whose_local_only_cannot_be_read_is_held_as_local_only(desk, monkeypatch):
    pond = _folder(desk, "Pond", older_local_only=False)
    desk.platform.config.notice_to_destination = False  # made quietly; the phone is asked below
    await _pass(desk)
    (row,) = _rows(desk)
    assert row.local_only is False
    _older_table(desk)
    with desk.engine.begin() as conn:
        conn.execute(sql("UPDATE proposalrecord SET local_only = NULL WHERE id = :i"), {"i": row.id})
    with session_scope(desk.engine) as db:
        assert db.get(ProposalRecord, row.id).local_only is None
    desk.platform.config.notice_to_destination = True
    assert NP.send_one(desk.platform, row.id, store=desk.poll.prompt_store, notifier=desk.platform.notifier) == []
    assert desk.fake.sent == []
    assert N.line_for_turn(desk.platform, folder=pond, local_turn=False) is None
    assert _noticed(desk, row.id)["extra"]["local_only"] is True
    monkeypatch.setattr(egress, "may_recall_local_only_chats", lambda: False)
    assert "Pond" not in await _listed(desk)
    # The bus stamp, for a row whose switch cannot be read.
    with session_scope(desk.engine) as db:
        rec = db.get(ProposalRecord, row.id)
        db.expunge(rec)
    desk.published.clear()
    await asyncio.to_thread(desk.platform.intent._announce_backlog, rec)
    (event,) = desk.published
    assert event.get(LOCAL_ONLY_KEY) is True


def test_a_waiting_row_folded_with_local_only_work_becomes_local_only(desk):
    """``add_backlog``'s fold may only NARROW: the same subject seen again
    with Local only work makes the waiting row Local only."""
    _folder(desk, "Pond", older_local_only=False)
    N.pass_once(desk.platform)
    (row,) = _rows(desk)
    assert row.local_only is False
    again = desk.platform.intent.add_backlog(
        title=row.title, task="", source=N.SOURCE, kind=row.kind, subject_key=row.subject_key, folder=row.folder,
        evidence=row.decoded_evidence(), local_only=True)
    assert again is not None and again.id == row.id
    (row,) = _rows(desk)
    assert row.local_only is True
    # …and never the other way.
    desk.platform.intent.add_backlog(
        title=row.title, task="", source=N.SOURCE, kind=row.kind, subject_key=row.subject_key, folder=row.folder,
        evidence=row.decoded_evidence(), local_only=False)
    (row,) = _rows(desk)
    assert row.local_only is True


def _older_work_table(s, column: str) -> None:
    """The work record as an older database holds it: ``column`` added by the
    reconciler, so NULL is allowed (as ``_older_table`` does for proposals)."""
    with s.engine.begin() as conn:
        ddl = conn.execute(sql("SELECT sql FROM sqlite_master WHERE type='table' AND name='workentry'")).scalar()
        assert ddl and f"{column} BOOLEAN NOT NULL" in ddl, ddl
        conn.execute(sql("ALTER TABLE workentry RENAME TO workentry_h5_old"))
        conn.execute(sql(ddl.replace(f"{column} BOOLEAN NOT NULL", f"{column} BOOLEAN")))
        conn.execute(sql("INSERT INTO workentry SELECT * FROM workentry_h5_old"))
        conn.execute(sql("DROP TABLE workentry_h5_old"))


@pytest.mark.asyncio
@pytest.mark.parametrize("column", ["local_only", "keep_home"])
async def test_an_older_work_entry_whose_switch_cannot_be_read_gives_a_local_only_row(desk, column):
    """H-5 review: the folder's OLDER work has its switch NULL (an older
    table): unsure, so the row is Local only (fail closed). The newest work
    is plainly not Local only."""
    from iron_jarvis.workmap import keys

    garden = _folder(desk, "Garden", older_local_only=False)
    _older_work_table(desk, column)
    with desk.engine.begin() as conn:
        older = conn.execute(sql("SELECT id FROM workentry WHERE folder_key = :k ORDER BY updated_at LIMIT 1"),
                             {"k": keys.folder_key(garden)}).scalar()
        conn.execute(sql(f"UPDATE workentry SET {column} = NULL WHERE id = :i"), {"i": older})
        got = conn.execute(sql(f"SELECT {column} FROM workentry WHERE folder_key = :k ORDER BY updated_at"),
                           {"k": keys.folder_key(garden)}).scalars().all()
    assert got == [None, 0], got
    await _pass(desk)
    (row,) = _rows(desk)
    assert row.folder == garden
    assert row.local_only is True, f"an older entry's {column} that cannot be read holds the row home"
    assert desk.fake.sent == []


@pytest.mark.asyncio
async def test_a_folder_whose_work_cannot_be_read_gives_a_local_only_row(desk, monkeypatch):
    """H-5 review: the read of whether the folder holds Local only work
    RAISES (only that read; the rest of the pass is real): the row is made
    Local only (fail closed), and the phone gets nothing."""
    from contextlib import contextmanager

    real = N.session_scope
    failed: list[str] = []

    class _Db:
        def __init__(self, db):
            self._db = db

        def exec(self, stmt, *a, **k):
            text = str(stmt)
            where = text.split("WHERE", 1)[1] if "WHERE" in text else ""
            if "workentry" in text and ("local_only" in where or "keep_home" in where):
                failed.append(text)
                raise RuntimeError("the work record could not be read")
            return self._db.exec(stmt, *a, **k)

        def __getattr__(self, name):
            return getattr(self._db, name)

    @contextmanager
    def scope(engine, *a, **k):
        with real(engine, *a, **k) as db:
            yield _Db(db)

    monkeypatch.setattr(N, "session_scope", scope)
    pond = _folder(desk, "Pond", older_local_only=False)  # nothing Local only on record
    await _pass(desk)
    assert failed, "the folder's Local only read was reached"
    (row,) = _rows(desk)
    assert row.folder == pond
    assert row.local_only is True, "a folder whose Local only cannot be read gives a Local only row"
    assert desk.fake.sent == []
