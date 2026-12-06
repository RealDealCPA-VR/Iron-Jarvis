"""18-c (H-6): the walls of what a kept change tells, closed by kind, and the
put-back race.

Through the real app factory, the real chat lanes (the model a stub that
records its system prompt), the real stores and the real results page. The
client map is a made-up record (as in the v1.501 wall tests); names and
folders are made up. No sleeps: a race is run by doing the other press or
count at an injected point between this one's read and its write.

  W1 a kept ``went_wrong`` or ``reflected`` preference whose evidence links
     no chat and no run tells nothing, in BOTH chat lanes (``chat_turn.py``
     and ``routes/chat.py``); one linking a chat with no client is told in
     both (so the lanes do tell such rows).
  W2 a lesson's result is walled by EVERY field a chat reader tells of it
     (``inbox/tools.LESSON_TOLD_FIELDS``): its folder, its title (the
     lesson's text) and its words (an undone one's words): naming a client in
     any one, in a folder no client owns, is told only inside that client's
     wall.
  W3 two Undo presses on one change apply once and record once (the second
     press lands between the first's read and its claim); two counts that
     find the same change put back reopen it once (the second count lands
     between the first's read and its write).
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness.library_models import ACCEPTED as LIB_ACCEPTED
from iron_jarvis.harness.library_models import HarnessLibraryRecord
from iron_jarvis.harness.sessions import folder_key
from iron_jarvis.improve import results as R
from iron_jarvis.improve import undo_change as UC
from iron_jarvis.improve.models import ChangeResultRecord
from iron_jarvis.learning import preferences as prefs
from iron_jarvis.learning.models import LessonRecord
from iron_jarvis.workmap.clients import store, wall
from tests.test_chat_turn_stop_v1241 import _drive_stream
from tests.test_next_leaps_18c_kinds import (
    ACCEPTED_AT,
    LATER,
    SOON,
    _add,
    _coding,
    _told,
    _worse_preference,
    desk,  # noqa: F401 — the fixture
)
from tests.test_north_star_lessons_wall_v1501 import H, S, _map
from tests.test_preferences_v1305 import _body, _capture_complete, _capture_stream


# --------------------------------------------------------------------------- #
# W1 a walled preference whose evidence links nothing tells nothing
# --------------------------------------------------------------------------- #

LINKED = "Linked correction words, told where its chat is."
#: Evidence that links no chat and no run, by shape.
UNLINKED = {
    "no_evidence": None,
    "an_empty_list": json.dumps([]),
    "an_entry_with_no_link": json.dumps([{"quote": "no, the other way", "at": "", "where": "chat", "link": ""}]),
    "a_link_to_neither": json.dumps([{"quote": "no, the other way", "at": "", "where": "chat",
                                      "link": "https://example.invalid/elsewhere"}]),
    "not_json": "not json at all",
}


def _lane_app(tmp_path):
    app = create_app(str(tmp_path / "d"))
    platform = app.state.platform
    return app, platform


def _saved_chat(engine, folder: str) -> str:
    with session_scope(engine) as db:
        rec = ChatThreadRecord(title="March", messages_json="[]", setup_json=json.dumps({"workspace_dir": folder}))
        db.add(rec)
        db.commit()
        return rec.id


@pytest.mark.parametrize("source", [prefs.SOURCE_WENT_WRONG, prefs.SOURCE_REFLECTED])
def test_a_walled_preference_whose_evidence_links_nothing_tells_nothing_in_either_lane(tmp_path, source):
    app, platform = _lane_app(tmp_path)
    e = platform.engine
    plain = _saved_chat(e, str(tmp_path / "plain-folder"))
    rows = [LessonRecord(text=LINKED, source=source, status="confirmed", origin="noticed", weight=5,
                         evidence_json=json.dumps([prefs.chat_evidence("no, the other way", plain)]))]
    words = {}
    for shape, ev in UNLINKED.items():
        words[shape] = f"Unlinked words, shape {shape.replace('_', ' ')}."
        rows.append(LessonRecord(text=words[shape], source=source, status="confirmed", origin="noticed",
                                 weight=5, evidence_json=ev))
    _add(e, *rows)

    seen: list[str] = []
    _capture_complete(platform, seen)
    r = TestClient(app).post("/chat", json=_body("hello there"))
    assert r.status_code == 200, r.text
    sseen: list[str] = []
    _capture_stream(platform, sseen)
    frames = asyncio.run(_drive_stream(app, _body("hello again")))
    assert [d for ev, d in frames if ev == "done"], frames

    for lane, prompts in (("POST", seen), ("stream", sseen)):
        assert prompts, f"the {lane} lane reached no model"
        prompt = prompts[-1]
        assert LINKED in prompt, f"the {lane} lane tells no walled row at all, so the pin below proves nothing"
        for shape, text in words.items():
            assert text not in prompt, f"the {lane} lane told a {source} row whose evidence is {shape}"


# --------------------------------------------------------------------------- #
# W2 a lesson's result is walled by every field it tells
# --------------------------------------------------------------------------- #

UNOWNED = "C:/work/site"
PLAIN_TEXT = "Run the page tests before saying done."


def _lesson_result(desk, *, folder: str, text: str, undone_words: str = "") -> str:  # noqa: F811
    e = desk.engine
    row = HarnessLibraryRecord(folder_key=folder_key(folder), folder=folder, kind="lesson", status=LIB_ACCEPTED,
                               text=text, decided_at=ACCEPTED_AT)
    _add(e, row)
    _coding(e, ACCEPTED_AT - timedelta(days=5), 8, 10, folder=folder)
    _coding(e, ACCEPTED_AT + timedelta(hours=1), 4, 10, folder=folder)
    R.refresh(e, now=LATER)
    rid = f"lesson:{row.id}"
    if undone_words:
        with session_scope(e) as db:
            res = db.get(ChangeResultRecord, rid)
            res.undone_at = LATER - timedelta(days=1)
            res.undone_words = undone_words
            db.add(res)
            db.commit()
    return rid


#: field -> (folder, lesson text, undone words): the client is named in that
#: field only.
BY_FIELD = {
    "target": (H.replace("\\", "/") + "/site", PLAIN_TEXT, ""),
    "title": (UNOWNED, "Run the Hartleys page tests before saying done.", ""),
    "words": (UNOWNED, PLAIN_TEXT, "Forgot the lesson the Hartleys team asked for."),
}


@pytest.mark.parametrize("field", sorted(BY_FIELD))
def test_a_lesson_naming_a_client_in_any_field_is_told_only_inside_that_clients_wall(desk, monkeypatch, field):  # noqa: F811
    from iron_jarvis.inbox import tools as IT

    assert set(BY_FIELD) == set(IT.LESSON_TOLD_FIELDS)
    cmap = _map()
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)
    monkeypatch.setattr(R, "utcnow", lambda: LATER)
    folder, text, undone = BY_FIELD[field]
    rid = _lesson_result(desk, folder=folder, text=text, undone_words=undone)
    e = desk.engine

    def leaks(out) -> bool:
        blob = out.output + json.dumps(out.data, default=str)
        return "Hartleys" in blob or "Run the" in blob

    for turn in (wall.turn_wall(e, S, "did the lesson help?"), wall.turn_wall(e, UNOWNED, "did it help?")):
        with wall.turn_scope(turn):
            out = _told(desk, IT.RESULTS)
            assert not leaks(out), (field, out.output)
            assert IT.RESULT_WALLED_TITLE in out.output, (field, out.output)
            listed = _told(desk, IT.LIST)
            assert "Hartleys" not in listed.output, (field, listed.output)
    with wall.turn_scope(wall.turn_wall(e, H, "did the lesson help?")):
        own = _told(desk, IT.RESULTS)
    assert "Run the" in own.output and IT.RESULT_WALLED_TITLE not in own.output, (field, own.output)
    assert rid


# --------------------------------------------------------------------------- #
# W3 the races, without sleeps
# --------------------------------------------------------------------------- #


def _forgets(engine) -> list[ToolInvocation]:
    with session_scope(engine) as db:
        return list(db.exec(select(ToolInvocation).where(ToolInvocation.tool == "preference_forget")))


def test_two_undo_presses_on_one_change_apply_once_and_record_once(desk, monkeypatch):  # noqa: F811
    """The second press lands between the first press's read of the row
    (and its "is it still in force?" read) and its claim. The claim's
    compare-and-set on ``undone_at`` refuses the first: one forget, one
    ledger row, and the result stays undone."""
    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    real = UC._taken_back_now
    other: list[dict] = []
    started: list[bool] = []

    def racing(engine, row, way):  # noqa: ANN001
        words = real(engine, row, way)
        if not started:
            started.append(True)
            # In this worker thread, with no loop of its own: the other press, whole.
            other.append(asyncio.run(UC.undo_accepted_change(SimpleNamespace(platform=desk.platform), rid)))
        return words

    monkeypatch.setattr(UC, "_taken_back_now", racing)
    r = desk.client.post(f"/changes/results/{rid}/undo")
    assert other and other[0]["ok"] is True, other
    assert r.status_code == 409 and r.json()["detail"] == "This change was already undone.", r.text
    assert len(_forgets(e)) == 1, "the change was undone twice"
    with session_scope(e) as db:
        row = db.get(ChangeResultRecord, rid)
        assert row.undone_at is not None and str(row.undone_words or "").startswith("Forgot the preference")
        assert UC.loads(row.undo_json).get("undone_by") == other[0]["journal"]


def test_two_counts_that_find_a_change_put_back_reopen_it_once(desk, monkeypatch):  # noqa: F811
    """Undo this change, then Activity's Undo of it: the change is in force
    again. Two counts read the row as put back; the second count runs whole
    between the first's read and its write. The compare-and-set on
    ``undone_at`` lets only one reopen it: it is counted again once, kept
    once, at the time of the count that won."""
    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    body = desk.client.post(f"/changes/results/{rid}/undo").json()
    assert desk.client.post(f"/undo/{body['journal']}").status_code == 200
    first_at, second_at = SOON + timedelta(days=2), SOON + timedelta(days=1)
    real = UC.put_back
    other: list[list[str]] = []
    started: list[bool] = []

    def racing(db, row):  # noqa: ANN001
        got = real(db, row)
        if not started:
            started.append(True)
            other.append(UC.reopen_put_back(e, [rid], second_at))  # its own session, its own connection
        return got

    monkeypatch.setattr(UC, "put_back", racing)
    first = UC.reopen_put_back(e, [rid], first_at)
    assert other == [[rid]], other
    assert first == [], "a change put back was reopened twice"
    with session_scope(e) as db:
        row = db.get(ChangeResultRecord, rid)
        assert row.undone_at is None and row.undone_words is None
        assert row.kept_at == second_at, "the count that lost wrote over the one that won"
        assert UC.loads(row.undo_json).get("put_back_at") == second_at.isoformat()
