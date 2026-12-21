"""Next leaps 04-d (build-out plan R5.3, idea 04 "Pick up where you left off"):
by month and by year (``docs/next-leaps/01-comes-to-you-and-scroll-back.md``).

A confirmed client's page shows a line per month and per year: pieces of
work, files, decisions, open items opened and closed (``GET /clients/{id}``'s
``rollups``, ``workmap/rollups``, table ``workrollup``). Pinned here:

* the lines are DERIVED from the record with no model call (the counts, the
  decisions of current recaps only, the calendar month);
* they are rewritten only when what they count changed (the stamp);
* they are REMOVED by forget and by a source that is gone, in the same write,
  under the roll-ups' ONE lock (a count read before the forget is never
  written after it);
* only a confirmed client counts, and only folders the one resolver gives to
  it (another client's folder inside one of its folders never);
* the daily pass is paced: a first wait, at most a fixed number of clients a
  pass, a day between passes, no pass while a reply is written;
* a read that fails says so in words, never "nothing here";
* the owner's screen only: no prompt seam reads it.

Made-up names and folders only; nothing is looked up on disk.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import new_id, utcnow
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import chat_turn
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import keys
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap import rollups
from iron_jarvis.workmap.clients import names, store
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import (
    OPEN_ITEM_DONE,
    RECAP_KEPT,
    WorkClient,
    WorkClientFolder,
    WorkEntry,
    WorkOpenItem,
    WorkRecap,
    WorkRollup,
)

HART = r"D:\Work\Hartleys"
HART_SCANS = r"E:\Scans\Hartleys"
INNER = HART + r"\Lee"  # inside Hartleys' folder, but Lee's own
SMITH = r"D:\Work\Smith"
SRC = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    monkeypatch.setattr(chat_turn, "GROUNDING_SOFT_S", 60.0)
    monkeypatch.setitem(store._LOOP, "loop", None)
    # Months on the UTC calendar, so a test's days never cross a month edge
    # on this PC's own clock.
    monkeypatch.setattr(B, "_local_zone", lambda: timezone.utc)
    app = create_app(str(tmp_path / "home"))
    s = SimpleNamespace(app=app, client=TestClient(app), platform=app.state.platform)
    s.engine = s.platform.engine
    s.wm = work_map(s.engine, s.platform.config.home)
    return s


def _at(year: int, month: int, day: int = 10) -> datetime:
    return datetime(year, month, day, 12, 0, tzinfo=timezone.utc)


def _chat(s, folder, title, when: datetime, *, docs=()) -> str:
    messages = [{"role": "user", "content": "please"},
                {"role": "assistant", "content": "done", "documents": list(docs)}]
    with session_scope(s.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages),
                               setup_json=json.dumps({"workspace_dir": folder}), updated_at=when)
        db.add(rec)
        db.commit()
        return rec.id


def _recap(s, tid, *lines, stale=False):
    with session_scope(s.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        kept = rec.updated_at - timedelta(minutes=5) if stale else rec.updated_at
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT, text="\n".join(lines),
                         source_updated=R.stamp_of(kept), created_at=kept))
        db.commit()


def _client(s, folder, name) -> str:
    r = s.client.post("/clients", json={"folder": folder, "name": name})
    assert r.status_code == 200, r.text
    return r.json()["client"]["id"]


def _page(s, cid):
    s.wm.refresh(force=True)
    r = s.client.get(f"/clients/{cid}")
    assert r.status_code == 200, r.text
    return r.json()["rollups"]


def _line(lines, key):
    got = [ln for ln in lines if ln["key"] == key]
    assert len(got) == 1, (key, lines)
    return got[0]


def _stored(s) -> list[WorkRollup]:
    with session_scope(s.engine) as db:
        return list(db.exec(select(WorkRollup)))


def _hartleys(s):
    """Hartleys with two folders: two pieces in March 2025 (three files and
    one; two decisions, one stale recap that counts none), one in April 2025,
    one in March 2026; one open item opened in March 2025 and closed in
    April 2025. Smith's own work, and Lee's inside Hartleys' folder."""
    hid = _client(s, HART, "Hartleys")
    assert s.client.post(f"/clients/{hid}/folders", json={"folder": HART_SCANS}).status_code == 200
    _client(s, SMITH, "Smith")
    # Lee's own folder inside Hartleys' (written straight into the record, as
    # an older build may have left it): the one resolver gives it to Lee.
    lid = new_id("client")
    with session_scope(s.engine) as db:
        db.add(WorkClient(id=lid, name="Lee", name_key=names.name_key("Lee"), signature=names.signature("Lee"),
                          status="confirmed", how="added", confirmed_at=utcnow(), decided_at=utcnow()))
        db.add(WorkClientFolder(folder_key=keys.folder_key(INNER), client_id=lid, folder=INNER, how="added"))
        db.commit()
    store.bump_version()
    a = _chat(s, HART, "Plan the spring catalogue", _at(2025, 3, 5),
              docs=[HART + r"\a.docx", HART + r"\b.docx", HART + r"\c.pdf"])
    b = _chat(s, HART_SCANS, "Sort the scanned letters", _at(2025, 3, 20), docs=[HART_SCANS + r"\d.pdf"])
    c = _chat(s, HART, "Reply to the printer", _at(2025, 4, 2))
    d = _chat(s, HART, "Plan the spring catalogue", _at(2026, 3, 4))
    smith = _chat(s, SMITH, "Smith catalogue", _at(2025, 3, 6), docs=[SMITH + r"\s.pdf"])
    lee = _chat(s, INNER, "Lee letters", _at(2025, 3, 7))
    s.wm.refresh(force=True)
    _recap(s, a, "Done: Drafted the cover", "Decided: Use the blue cover", "Decided: Print 200 copies")
    _recap(s, b, "Decided: Keep the letters in date order", stale=True)
    _recap(s, smith, "Decided: Smith wants the green logo")
    _recap(s, lee, "Decided: Lee keeps the old address")
    with session_scope(s.engine) as db:
        db.add(WorkOpenItem(id="open_00000000000a", entry_id=f"chat:{a}", folder_key="d:/work/hartleys",
                            folder=HART, text="Ask Ann about the paper", status=OPEN_ITEM_DONE,
                            opened_at=_at(2025, 3, 5).replace(tzinfo=None),
                            closed_at=_at(2025, 4, 3).replace(tzinfo=None)))
        db.commit()
    return hid, (a, b, c, d, smith, lee)


# --------------------------------------------------------------------------- #
# derived
# --------------------------------------------------------------------------- #
def test_a_line_per_month_and_per_year_is_counted_from_the_record(scene):
    hid, _ids = _hartleys(scene)
    got = _page(scene, hid)
    assert got["unreadable"] is False and got["words"] == ""
    assert [m["key"] for m in got["months"]] == ["2026-03", "2025-04", "2025-03"]
    march = _line(got["months"], "2025-03")
    # Two pieces (Smith's and Lee's never), four files, two decisions (the
    # stale recap counts none), one item opened.
    assert (march["pieces"], march["files"], march["decisions"], march["opened"], march["closed"]) == (2, 4, 2, 1, 0)
    assert [d["text"] for d in march["decided"]] == ["Use the blue cover", "Print 200 copies"]
    april = _line(got["months"], "2025-04")
    assert (april["pieces"], april["files"], april["decisions"], april["opened"], april["closed"]) == (1, 0, 0, 0, 1)
    assert [y["key"] for y in got["years"]] == ["2026", "2025"]
    year = _line(got["years"], "2025")
    assert (year["pieces"], year["files"], year["decisions"], year["opened"], year["closed"]) == (3, 4, 2, 1, 1)
    # Nothing of another client's anywhere in it.
    text = json.dumps(got)
    assert "green logo" not in text and "old address" not in text


def test_lines_are_rewritten_only_when_what_they_count_changed(scene):
    hid, _ids = _hartleys(scene)
    _page(scene, hid)
    cmap = store.load_map(scene.engine)
    before = {r.id: (r.stamp, r.updated_at) for r in _stored(scene)}
    assert before
    assert rollups.refresh_client(scene.engine, cmap, hid) is False
    assert {r.id: (r.stamp, r.updated_at) for r in _stored(scene)} == before
    # New work in May 2026: counted again.
    _chat(scene, HART, "Send the proofs", _at(2026, 5, 1))
    scene.wm.refresh(force=True)
    assert rollups.refresh_client(scene.engine, cmap, hid) is True
    got = _page(scene, hid)
    assert _line(got["months"], "2026-05")["pieces"] == 1
    assert _line(got["years"], "2026")["pieces"] == 2


def test_a_closed_item_and_a_rewritten_recap_change_the_lines(scene):
    hid, (a, *_rest) = _hartleys(scene)
    _page(scene, hid)
    with session_scope(scene.engine) as db:
        db.get(WorkRecap, f"chat:{a}").text = "Decided: Use the blue cover"
        db.commit()
    got = _page(scene, hid)
    assert _line(got["months"], "2025-03")["decisions"] == 1


# --------------------------------------------------------------------------- #
# removed
# --------------------------------------------------------------------------- #
def test_forget_removes_the_lines_in_the_same_write_and_the_next_read_counts_what_is_left(scene):
    hid, _ids = _hartleys(scene)
    _page(scene, hid)
    assert any("blue cover" in r.decided_json for r in _stored(scene))
    assert scene.wm.forget(HART)["ok"]
    # In the forget's own write: nothing of it is left in the table.
    assert _stored(scene) == []
    got = _page(scene, hid)
    assert [m["key"] for m in got["months"]] == ["2025-03"]
    assert "blue cover" not in json.dumps(got)
    assert all("blue cover" not in r.decided_json for r in _stored(scene))


def test_a_source_that_is_gone_takes_the_lines_with_it(scene):
    hid, (a, *_rest) = _hartleys(scene)
    _page(scene, hid)
    with session_scope(scene.engine) as db:
        db.delete(db.get(ChatThreadRecord, a))
        db.commit()
    scene.wm.refresh(force=True)
    assert all("blue cover" not in r.decided_json for r in _stored(scene))
    got = _page(scene, hid)
    assert _line(got["months"], "2025-03")["pieces"] == 1


def _paused_count(s, monkeypatch, hid, where: str):
    """Start counting ``hid`` in a thread that stops in ``rollups.<where>``
    (after its inputs were read, before or after its first write). Returns
    ``(thread, go)``: set ``go`` to let it finish."""
    s.wm.refresh(force=True)
    cmap = store.load_map(s.engine)
    counted = threading.Event()
    go = threading.Event()
    real = getattr(rollups, where)

    def slow(*args, **kw):
        counted.set()
        assert go.wait(10)
        return real(*args, **kw)

    monkeypatch.setattr(rollups, where, slow)
    counting = threading.Thread(target=rollups.refresh_client, args=(s.engine, cmap, hid))
    counting.start()
    assert counted.wait(10)
    return counting, go


# ``_stamp``: the inputs are read and nothing is written yet, so only
# ROLLUP_LOCK holds the forget back (SQLite's own write lock is not taken
# until the first write). ``_derive``: after the first write.
@pytest.mark.parametrize("where", ["_stamp", "_derive"])
def test_a_count_read_before_a_forget_is_never_written_after_it(scene, monkeypatch, where):
    hid, _ids = _hartleys(scene)
    counting, go = _paused_count(scene, monkeypatch, hid, where)
    forgetting = threading.Thread(target=scene.wm.forget, args=(HART,))
    forgetting.start()
    forgetting.join(0.5)
    # The forget waits for the count (one lock): nothing of it has landed yet ...
    assert forgetting.is_alive()
    with session_scope(scene.engine) as db:
        assert list(db.exec(select(WorkEntry).where(WorkEntry.folder_key == keys.folder_key(HART))))
    go.set()
    counting.join(10)
    forgetting.join(10)
    # ... so it lands after it, and the forgotten folder's decisions are gone.
    assert all("blue cover" not in r.decided_json for r in _stored(scene))


def test_a_count_read_before_a_source_went_is_never_written_after_it(scene, monkeypatch):
    hid, (a, *_rest) = _hartleys(scene)
    counting, go = _paused_count(scene, monkeypatch, hid, "_stamp")
    with session_scope(scene.engine) as db:
        db.delete(db.get(ChatThreadRecord, a))
        db.commit()
    refreshing = threading.Thread(target=scene.wm.refresh, kwargs={"force": True})
    refreshing.start()
    refreshing.join(3)
    # The gone source's removal waits for the count (one lock) ...
    assert refreshing.is_alive()
    go.set()
    counting.join(10)
    refreshing.join(10)
    assert not refreshing.is_alive()
    # ... so it lands after it, and the gone chat's decisions go with it.
    assert all("blue cover" not in r.decided_json for r in _stored(scene))


def test_only_a_confirmed_client_reads_anything_and_its_lines_go_when_it_is_not_one(scene):
    hid, _ids = _hartleys(scene)
    assert _page(scene, hid)["months"]
    r = scene.client.post(f"/clients/{hid}/decline", json={"expect": "confirmed"})
    assert r.status_code == 200, r.text
    # In the decline's own write.
    with session_scope(scene.engine) as db:
        assert not list(db.exec(select(WorkRollup).where(WorkRollup.scope_key == hid)))
    assert _page(scene, hid) is None
    with session_scope(scene.engine) as db:
        assert not list(db.exec(select(WorkRollup).where(WorkRollup.scope_key == hid)))


def test_a_client_declined_after_the_map_was_read_keeps_no_lines(scene):
    hid, _ids = _hartleys(scene)
    scene.wm.refresh(force=True)
    cmap = store.load_map(scene.engine)  # read while it is still a client
    r = scene.client.post(f"/clients/{hid}/decline", json={"expect": "confirmed"})
    assert r.status_code == 200, r.text
    assert rollups.refresh_client(scene.engine, cmap, hid) is False
    with session_scope(scene.engine) as db:
        assert not list(db.exec(select(WorkRollup).where(WorkRollup.scope_key == hid)))


@pytest.mark.parametrize("how", ["decline", "unconfirm"])
def test_a_count_that_read_a_client_as_confirmed_never_writes_after_it_stops_being_one(scene, monkeypatch, how):
    # The count read "confirmed" and its inputs; the client stops being one
    # before the count writes. One lock: the change waits, then drops the lines.
    hid, _ids = _hartleys(scene)
    if how == "unconfirm":
        # Undo takes back only what the Yes made: the second folder goes first.
        with session_scope(scene.engine) as db:
            db.delete(db.get(WorkClientFolder, keys.folder_key(HART_SCANS)))
            db.commit()
        store.bump_version()
    counting, go = _paused_count(scene, monkeypatch, hid, "_stamp")
    if how == "decline":
        change = threading.Thread(target=store.decline, args=(scene.platform, hid), kwargs={"expect": "confirmed"})
    else:
        change = threading.Thread(target=store.unconfirm, args=(scene.platform, hid), kwargs={"back_to": "gone"})
    change.start()
    change.join(0.5)
    assert change.is_alive()
    go.set()
    counting.join(10)
    change.join(10)
    assert not change.is_alive()
    with session_scope(scene.engine) as db:
        row = db.get(WorkClient, hid)
        assert row is None or row.status != "confirmed"
        assert not list(db.exec(select(WorkRollup).where(WorkRollup.scope_key == hid)))


def test_a_read_that_fails_says_so_in_words(scene, monkeypatch):
    hid, _ids = _hartleys(scene)

    def boom(*a, **k):
        raise RuntimeError("the table could not be read")

    monkeypatch.setattr(rollups, "refresh_client", boom)
    got = _page(scene, hid)
    assert got["unreadable"] is True and got["words"] == rollups.UNREADABLE_WORDS
    assert got["months"] == [] and got["years"] == []


# --------------------------------------------------------------------------- #
# paced
# --------------------------------------------------------------------------- #
def test_the_pass_takes_a_fixed_number_of_clients_and_removes_ones_no_longer_confirmed(scene):
    names_ = ["Ashford", "Brookes", "Carver"]
    ids = [_client(scene, rf"D:\Work\{n}", n) for n in names_]
    for n in names_:
        _chat(scene, rf"D:\Work\{n}", "Plan the catalogue", _at(2025, 3, 5))
    scene.wm.refresh(force=True)
    with session_scope(scene.engine) as db:
        db.add(WorkRollup(id="client:client_gone:month:2025-01", scope="client", scope_key="client_gone",
                          period="month", period_key="2025-01", decided_json='[{"text":"old"}]', stamp="x"))
        db.commit()
    rollups._NEXT["at"] = 0
    first = rollups.one_pass(scene.platform, limit=2)
    assert first == {"looked": 2, "rebuilt": 2, "more": True}
    second = rollups.one_pass(scene.platform, limit=2)
    assert second == {"looked": 1, "rebuilt": 1, "more": False}
    keys_now = {r.scope_key for r in _stored(scene)}
    assert keys_now == set(ids)
    # Nothing changed: the next pass rewrites nothing.
    assert rollups.one_pass(scene.platform, limit=5)["rebuilt"] == 0


def test_a_reply_that_starts_mid_pass_stops_the_pass_before_the_next_client(scene):
    # Review 2 of 04-d: the pass asks before EVERY client, not only before
    # it starts. A reply that starts after the first client stops it there;
    # the next pass goes on at the second.
    names_ = ["Ashford", "Brookes", "Carver"]
    for n in names_:
        _client(scene, rf"D:\Work\{n}", n)
        _chat(scene, rf"D:\Work\{n}", "Plan the catalogue", _at(2025, 3, 5))
    scene.wm.refresh(force=True)
    rollups._NEXT["at"] = 0
    asks: list[int] = []

    def busy():
        asks.append(1)
        return len(asks) > 1  # free for the first client, then a reply

    got = rollups.one_pass(scene.platform, limit=3, busy=busy)
    assert got == {"looked": 1, "rebuilt": 1, "more": True}
    assert len({r.scope_key for r in _stored(scene)}) == 1
    got = rollups.one_pass(scene.platform, limit=3, busy=lambda: False)
    assert got == {"looked": 2, "rebuilt": 2, "more": False}
    assert len({r.scope_key for r in _stored(scene)}) == 3


def test_the_loop_waits_first_once_a_day_and_never_while_a_reply_is_written():
    naps: list[float] = []
    passes: list[int] = []
    busy = {"now": True}

    class Stop(Exception):
        pass

    async def nap(seconds):
        naps.append(seconds)
        if sum(naps) >= rollups.LOOP_FIRST_S + 3 * rollups.LOOP_IDLE_S:
            raise Stop()

    def fake_pass(platform, **kw):
        assert kw.get("busy") is not None  # the pass asks again per client
        passes.append(1)
        return {"looked": 1, "rebuilt": 0, "more": False}

    ticks: list[bool] = []
    d = SimpleNamespace(platform=SimpleNamespace(engine=None))
    real = rollups.one_pass
    rollups.one_pass = fake_pass
    try:
        def is_busy():
            was = busy["now"]
            busy["now"] = False
            return was

        with pytest.raises(Stop):
            asyncio.run(rollups.rollup_loop(d, lambda ok, exc: ticks.append(ok), sleep=nap, busy=is_busy,
                                            step_s=rollups.LOOP_IDLE_S))
    finally:
        rollups.one_pass = real
    assert naps[0] == rollups.LOOP_FIRST_S
    # The first look found a reply being written: no pass, a short wait.
    assert naps[1] == rollups.LOOP_PACE_S
    # Then a pass a day.
    assert naps[2:] == [rollups.LOOP_IDLE_S] * len(naps[2:])
    assert len(passes) == len(naps) - 2 and ticks and all(ticks)


# --------------------------------------------------------------------------- #
# never told
# --------------------------------------------------------------------------- #
def test_no_prompt_seam_reads_the_month_and_year_lines():
    # Passive prompt seams never push rollups unasked; ``workmap/tools.py``
    # (explicit ``work_history`` tool calls) reads them only behind the Client
    # Wall and never on the phone or for another app (C3c).
    for path in [SRC / "daemon" / "chat_turn.py", SRC / "daemon" / "routes" / "chat.py",
                 SRC / "workmap" / "block.py", SRC / "workmap" / "clients" / "block.py",
                 SRC / "workmap" / "lookup.py"]:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "rollups" not in text and "workrollup" not in text.lower(), path
