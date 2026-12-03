"""Next leaps 40-b (master plan R3.34, idea 40 "Rewind the day"): Undo under
the reply that made the change.

Every tool call a chat reply makes is stamped with the reply's own turn
(``ToolInvocation.turn_id``) and its chat (``thread_id``), written by
``registry.invoke`` from the ``ToolContext`` BOTH chat lanes build (MIRROR
NOTE). ``GET /changes?turn_id=`` then answers that reply's changes in 40-a's
shape (settings, records, memory notes and files, a reply that only edited a
file included), what cannot be undone apart, and ``POST /changes/undo`` puts
them back newest first through the one Undo (``perform_undo``).

Pinned here, through the real daemon (``create_app``), the real lanes with a
scripted model (never the demo) and the real registry:

* a turn's setting change and file edit are both listed by its turn id, and
  another turn's are not, in BOTH lanes (drop the stamp in one lane and its
  case goes red);
* an edit-only reply shows its change and "Undo all" puts it back; a change
  made since is refused by name while the rest go back; newest first;
* what cannot be undone is listed apart and never offered; a key is named,
  never shown;
* rows the registry does not write carry the stamp too: a key saved on the
  reply's secure card (through the real card route), a calendar link a
  reply's call took off, and a call a restart cut off (its intent carries the
  stamp and the boot reconcile copies it);
* older replies, which carry no stamp, keep today's time window and never
  show another reply's changes; another chat's rows with the same turn id are
  not this reply's;
* the two columns are additive: an existing database gains them at start-up
  with its old rows readable, and their indexes are built BESIDE start-up
  (never in ``init_db``), partial, and used by the turn's query;
* a new chat's first turn names its chat once the page links it;
* the risk door's resolver still answers only for its own turn.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import select

from iron_jarvis.core import risk_door
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import undo as undo_routes
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse, ToolCall
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import PermissionEngine
from tests.test_chat_history_tools_v14350 import SECRET

THREAD = "chat-40b"


class _Scripted(LLMAdapter):
    """A real-model stand-in (never the demo): each round calls the next
    scripted tool, then answers *final*."""

    provider = "anthropic"
    model = "claude-opus-4-8"

    def __init__(self, calls: list[tuple[str, dict]], final: str = "Done.") -> None:
        self.calls, self.final, self.n = list(calls), final, 0

    async def complete(self, *, system, messages, tools, **_kw):
        self.n += 1
        if self.n <= len(self.calls):
            name, args = self.calls[self.n - 1]
            return LLMResponse(text="", tool_calls=[ToolCall(id=f"c{self.n}", name=name, arguments=args)])
        return LLMResponse(text=self.final)


def _app(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.permissions = PermissionEngine(
        {**p.config.permissions, "edit_file": "allow", "write_file": "allow", "read_file": "allow"}
    )
    ws = Path(p.config.home) / "uploads"
    ws.mkdir(parents=True, exist_ok=True)
    return app, p, ws


def _stream_done(client: TestClient, body: dict) -> dict:
    r = client.post("/chat/stream", json=body)
    assert r.status_code == 200, r.text
    done = None
    for block in r.text.split("\n\n"):
        lines = block.strip().splitlines()
        if lines and lines[0] == "event: done":
            done = json.loads("".join(ln[6:] for ln in lines[1:] if ln.startswith("data: ")))
    assert done is not None, r.text[-1500:]
    return done


def _ask(app, lane: str, turn: str, calls: list[tuple[str, dict]], *, thread: str = THREAD,
         words: str = "turn on dry run mode for autonomy and fix the note") -> dict:
    """One chat reply through the REAL lane, with its own named turn."""
    model = _Scripted(calls)
    app.state.platform.providers.get = lambda prov, m=None, _m=model: _m
    body = {
        "messages": [{"role": "user", "content": words}],
        "auto_tools": True,
        "approval_mode": "approve_for_me",
        "tools": ["edit_file", "write_file", "read_file", "config_set"],
        "turn_id": turn,
        "thread_id": thread,
    }
    client = TestClient(app)
    if lane == "post":
        r = client.post("/chat", json=body)
        assert r.status_code == 200, r.text
        return r.json()
    return _stream_done(client, body)


def _changes(client: TestClient, *turns: str, thread: str | None = THREAD, session: str = "") -> dict:
    params: list[tuple[str, str]] = [("turn_id", t) for t in turns]
    if thread is not None:
        params.append(("thread_id", thread))
    if session:
        params.append(("session_id", session))
    r = client.get("/changes", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _rows(body: dict) -> list[dict]:
    return [row for g in body["groups"] for row in g["rows"]]


def _edit(name: str, old: str, new: str) -> tuple[str, dict]:
    return ("edit_file", {"path": name, "old": old, "new": new})


# --------------------------------------------------------------------------- #
# The stamp, through BOTH real lanes.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("lane", ["post", "stream"])
def test_a_turns_setting_change_and_file_edit_are_listed_by_its_turn_id(tmp_path, lane):
    app, p, ws = _app(tmp_path)
    (ws / "notes.txt").write_text("alpha\n", encoding="utf-8")
    (ws / "other.txt").write_text("one\n", encoding="utf-8")
    p.config.autonomy_dry_run = False
    # Another reply of the same chat changes another file first.
    first = _ask(app, lane, "turn-a", [_edit("other.txt", "one", "two")], words="fix the other note")
    assert "edit_file" in first["tools_used"], first
    out = _ask(app, lane, "turn-b", [("config_set", {"key": "autonomy_dry_run", "value": "on"}),
                                     _edit("notes.txt", "alpha", "beta")])
    assert {"config_set", "edit_file"} <= set(out["tools_used"]), out["tools_used"]
    client = TestClient(app)

    b = _changes(client, "turn-b")
    assert b["stamped"] is True, b
    rows = _rows(b)
    assert sorted(r["kind"] for r in rows) == ["file", "setting"], rows
    assert any(r["target"] == "notes.txt" for r in rows), rows
    assert any("autonomy_dry_run" in r["what"] for r in rows), rows
    assert all(r["state"] == "can" and r["has_before_after"] for r in rows), rows
    assert b["count"] == 2 and b["cannot"] == [] and b["more"] is False
    assert "other.txt" not in json.dumps(b), "another reply's change is never this reply's"

    a = _changes(client, "turn-a")
    assert [r["target"] for r in _rows(a)] == ["other.txt"], a

    with session_scope(p.engine) as db:
        mine = list(db.exec(select(ToolInvocation).where(ToolInvocation.turn_id == "turn-b")))
    assert {i.tool for i in mine} >= {"config_set", "edit_file"}, [i.tool for i in mine]
    assert {i.thread_id for i in mine} == {THREAD}, "the stamp names the chat too"


@pytest.mark.parametrize("lane", ["post", "stream"])
def test_an_edit_only_reply_shows_its_change_and_undo_all_puts_it_back(tmp_path, lane):
    app, p, ws = _app(tmp_path)
    (ws / "plan.txt").write_text("draft one\n", encoding="utf-8")
    out = _ask(app, lane, "turn-edit", [_edit("plan.txt", "draft one", "draft two")], words="fix the plan")
    assert out["tools_used"] == ["edit_file"], out["tools_used"]
    assert (ws / "plan.txt").read_text(encoding="utf-8") == "draft two\n"
    client = TestClient(app)
    body = _changes(client, "turn-edit")
    (row,) = _rows(body)
    assert row["kind"] == "file" and row["target"] == "plan.txt" and row["state"] == "can", row

    r = client.post("/changes/undo", json={"action_ids": [row["id"]]})
    assert r.status_code == 200, r.text
    assert [x["id"] for x in r.json()["reverted"]] == [row["id"]], r.json()
    assert (ws / "plan.txt").read_text(encoding="utf-8") == "draft one\n"
    (after,) = _rows(_changes(client, "turn-edit"))
    assert after["state"] == "undone", after


def test_a_reply_that_changed_nothing_lists_no_change(tmp_path):
    app, _p, ws = _app(tmp_path)
    (ws / "read.txt").write_text("just read me\n", encoding="utf-8")
    out = _ask(app, "stream", "turn-read", [("read_file", {"path": "read.txt"})], words="read the note")
    assert out["tools_used"] == ["read_file"], out["tools_used"]
    body = _changes(TestClient(app), "turn-read")
    assert body["stamped"] is True and body["count"] == 0 and _rows(body) == [] and body["cannot"] == [], body


# --------------------------------------------------------------------------- #
# "Undo all": newest first, through the one Undo, a change made since named.
# --------------------------------------------------------------------------- #


def test_a_change_made_since_is_refused_by_name_and_the_rest_go_back(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "a.txt").write_text("a0\n", encoding="utf-8")
    (ws / "b.txt").write_text("b0\n", encoding="utf-8")
    _ask(app, "stream", "turn-two", [_edit("a.txt", "a0", "a1"), _edit("b.txt", "b0", "b1")], words="fix both")
    client = TestClient(app)
    ids = [r["id"] for r in _rows(_changes(client, "turn-two"))]
    assert len(ids) == 2
    (ws / "b.txt").write_text("the person's own edit\n", encoding="utf-8")
    body = client.post("/changes/undo", json={"action_ids": ids}).json()
    assert [x["target"] for x in body["reverted"]] == ["a.txt"], body
    (skip,) = body["skipped"]
    assert skip["target"] == "b.txt" and "changed again since" in skip["reason"], skip
    assert "Not put back: b.txt" in body["words"], body["words"]
    assert (ws / "a.txt").read_text(encoding="utf-8") == "a0\n"
    assert (ws / "b.txt").read_text(encoding="utf-8") == "the person's own edit\n"


@pytest.mark.asyncio
async def test_undo_all_goes_newest_first_through_the_one_undo(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "log.txt").write_text("v0\n", encoding="utf-8")
    await asyncio.to_thread(
        _ask, app, "stream", "turn-three",
        [_edit("log.txt", "v0", "v1"), _edit("log.txt", "v1", "v2"), _edit("log.txt", "v2", "v3")],
        words="edit the log three times",
    )
    listed = await asyncio.to_thread(_changes, TestClient(app), "turn-three")
    rows = _rows(listed)
    assert [r["target"] for r in rows] == ["log.txt"] * 3
    stamps = [r["at"] for r in rows]
    assert stamps == sorted(stamps, reverse=True), "the reply's changes are listed newest first"
    called: list[str] = []
    real = undo_routes.perform_undo

    async def spy(d, action_id, *, pressed=False):
        called.append(str(action_id))
        assert pressed is True, "the press is the consent (PG4)"
        return await real(d, action_id, pressed=pressed)

    undo_routes.perform_undo = spy
    try:
        oldest_first = [r["id"] for r in reversed(rows)]
        out = await undo_routes.undo_many(app.state.d, oldest_first, pressed=True)
    finally:
        undo_routes.perform_undo = real
    assert called == [r["id"] for r in rows] and len(out["reverted"]) == 3, (called, out)
    assert (ws / "log.txt").read_text(encoding="utf-8") == "v0\n"


# --------------------------------------------------------------------------- #
# What cannot be undone, and a key.
# --------------------------------------------------------------------------- #


def _stamped_row(p, turn: str, *, tool: str, reversibility: str, thread: str = THREAD,
                 journal_kind: str = "", session: str = "chat") -> str:
    with session_scope(p.engine) as db:
        inv = ToolInvocation(session_id=session, agent_run_id=session, tool=tool, ok=True, output="ran",
                             reversibility=reversibility, turn_id=turn, thread_id=thread)
        db.add(inv)
        if journal_kind:
            db.add(UndoJournal(action_id=inv.id, session_id=session, tool=tool, kind=journal_kind,
                               reversible=True, pre_inline=json.dumps({"path": "x.txt"})))
        db.commit()
        return inv.id


def test_what_cannot_be_undone_is_listed_apart_and_never_offered(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "c.txt").write_text("c0\n", encoding="utf-8")
    _ask(app, "stream", "turn-mixed", [_edit("c.txt", "c0", "c1")], words="fix c")
    sent = _stamped_row(p, "turn-mixed", tool="notify", reversibility="irreversible")
    # An older row that kept a journal entry anyway is still never a change.
    kept = _stamped_row(p, "turn-mixed", tool="notify", reversibility="irreversible", journal_kind="other")
    # Another reply's message is that reply's.
    _stamped_row(p, "turn-else", tool="notify", reversibility="irreversible")
    body = _changes(TestClient(app), "turn-mixed")
    assert [r["target"] for r in _rows(body)] == ["c.txt"], body
    assert {i for c in body["cannot"] for i in c["ids"]} == {sent, kept}, body["cannot"]
    assert all(c["state"] == "cannot" and "left this PC" in c["why"] for c in body["cannot"]), body["cannot"]
    assert all(r["id"] not in (sent, kept) for r in _rows(body)), "what left this PC is never offered an Undo"


def test_more_than_a_hundred_changes_are_said_never_offered_as_all(tmp_path):
    from iron_jarvis.settings import records_day as RD

    app, p, _ws = _app(tmp_path)
    for _ in range(RD.PAGE_MAX + 1):
        _stamped_row(p, "turn-big", tool="write_file", reversibility="reversible", journal_kind="file_restore")
    body = _changes(TestClient(app), "turn-big")
    assert body["more"] is True and body["count"] == RD.PAGE_MAX and len(_rows(body)) == RD.PAGE_MAX, body["count"]


def test_the_stamp_takes_a_new_chats_live_id_for_its_own_turn_only(tmp_path):
    from iron_jarvis.core.turn_ref import TurnRef, scope
    from iron_jarvis.tools.registry import turn_stamp

    live = TurnRef(turn_id="turn-live", thread_id=lambda: "chat-linked", looked_at=lambda: False)
    with scope(live):
        assert turn_stamp(_ctx(tmp_path, "turn-live")) == ("turn-live", "chat-linked")
        assert turn_stamp(_ctx(tmp_path, "turn-other")) == ("turn-other", None), "another turn never borrows it"
    assert turn_stamp(_ctx(tmp_path, "turn-live")) == ("turn-live", None)
    assert turn_stamp(_ctx(tmp_path, "")) == (None, None), "a call no reply made carries no stamp"
    long = _ctx(tmp_path, "t" * 500)
    assert len(turn_stamp(long)[0]) == 200


def test_a_key_saved_on_a_replys_card_is_under_that_reply_named_never_shown(tmp_path):
    """The secure card under a reply posts the value with that reply's turn
    and chat (dashboard ConfigCards → POST /config/secret): the key's own
    ledger row carries them, so the reply's line lists it, Undo all puts it
    back, and its value is never in the answer."""
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    p.connections._prober = lambda provider, cred: (True, f"{provider} reachable")
    r = client.post(
        "/config/secret",
        json={"name": "connection.openai", "value": SECRET, "turn_id": "turn-key", "thread_id": THREAD},
    )
    assert r.status_code == 200 and r.json()["status"] == "stored", r.text
    # A key saved with no reply (Connections, the chat box's paste guard) is
    # no reply's change; a stamp that is not a string is no stamp.
    for extra in ({}, {"turn_id": 7, "thread_id": THREAD}):
        r = client.post("/config/secret", json={"name": "voice_transcribe_key", "value": "plain-words-40b", **extra})
        assert r.status_code == 200, r.text
    raw = client.get("/changes", params=[("turn_id", "turn-key"), ("thread_id", THREAD)]).text
    body = json.loads(raw)
    (row,) = _rows(body)
    assert row["kind"] == "setting" and "connection.openai" in row["what"] and row["state"] == "can", row
    assert SECRET not in raw and SECRET[:12] not in raw
    assert "voice_transcribe_key" not in raw
    # Another chat's reply with the same turn id is not this one.
    assert _rows(_changes(client, "turn-key", thread="chat-other")) == []
    # Undo all puts it back through the one Undo.
    out = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert [x["id"] for x in out["reverted"]] == [row["id"]], out
    (after,) = _rows(_changes(client, "turn-key"))
    assert after["state"] == "undone", after


def test_a_calendar_link_a_reply_took_off_is_under_that_reply(tmp_path):
    from iron_jarvis.settings import records_apps as RA

    app, p, _ws = _app(tmp_path)
    link = "https://calendar.example.com/private/link40b/basic.ics"
    p.secrets.set(RA.CALENDAR_SECRET, link, kind="password")
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine, turn_id="turn-cal", thread_id=THREAD)
    out = asyncio.run(p.registry.get("app_disconnect").execute({"app": "calendar"}, ctx))
    assert out.ok, out.error
    raw = TestClient(app).get("/changes", params=[("turn_id", "turn-cal"), ("thread_id", THREAD)]).text
    (row,) = _rows(json.loads(raw))
    assert RA.CALENDAR_SECRET in row["what"] and row["state"] == "can", row
    assert link not in raw and "link40b" not in raw


# --------------------------------------------------------------------------- #
# Older replies, other turns, other chats.
# --------------------------------------------------------------------------- #


def test_older_replies_keep_the_time_window_and_never_show_another_replys_changes(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "shared.txt").write_text("s0\n", encoding="utf-8")
    _ask(app, "stream", "turn-old", [_edit("shared.txt", "s0", "s1")], words="fix it")
    _ask(app, "stream", "turn-new", [_edit("shared.txt", "s1", "s2")], words="fix it again")
    # The older reply was made before replies were stamped: its row has none.
    with session_scope(p.engine) as db:
        db.exec(text("UPDATE toolinvocation SET turn_id = NULL, thread_id = NULL WHERE turn_id = 'turn-old'"))
        db.commit()
    client = TestClient(app)
    assert _changes(client, "turn-old")["stamped"] is False, "an unstamped reply says so: the page keeps its window"
    window = {"since": "2000-01-01T00:00:00Z", "paths": [str(ws / "shared.txt")]}
    own = client.post("/chat/changes", json={**window, "turn_ids": ["turn-old"]}).json()
    (f,) = own["changes"]
    # Only its own (unstamped) write is in it: the newer reply's write is not
    # passed off as this reply's — the file reads as changed since.
    assert f["changed_since"] is True and f["status"] == "modified", f
    # A window that names no turn (a coding session, a pane) reads as before:
    # both writes are in it, the newest standing.
    (both,) = client.post("/chat/changes", json=window).json()["changes"]
    assert both["changed_since"] is False, both


def test_another_chats_rows_with_the_same_turn_id_are_not_this_replys(tmp_path):
    app, p, _ws = _app(tmp_path)
    mine = _stamped_row(p, "turn-same", tool="write_file", reversibility="reversible", journal_kind="file_restore")
    theirs = _stamped_row(p, "turn-same", tool="write_file", reversibility="reversible",
                          journal_kind="file_restore", thread="chat-other")
    unsaved = _stamped_row(p, "turn-same", tool="write_file", reversibility="reversible",
                           journal_kind="file_restore", thread="")
    ids = {r["id"] for r in _rows(_changes(TestClient(app), "turn-same"))}
    assert mine in ids and unsaved in ids and theirs not in ids, ids


def test_a_continued_reply_lists_both_of_its_turns(tmp_path):
    app, p, _ws = _app(tmp_path)
    first = _stamped_row(p, "turn-cut", tool="write_file", reversibility="reversible", journal_kind="file_restore")
    second = _stamped_row(p, "turn-more", tool="write_file", reversibility="reversible", journal_kind="file_restore")
    other = _stamped_row(p, "turn-else", tool="write_file", reversibility="reversible", journal_kind="file_restore")
    ids = {r["id"] for r in _rows(_changes(TestClient(app), "turn-cut", "turn-more"))}
    assert ids == {first, second} and other not in ids


def test_a_new_chats_first_turn_names_its_chat_once_linked(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "first.txt").write_text("f0\n", encoding="utf-8")
    _ask(app, "stream", "turn-first", [_edit("first.txt", "f0", "f1")], thread="", words="fix the first note")
    with session_scope(p.engine) as db:
        (row,) = list(db.exec(select(ToolInvocation).where(ToolInvocation.turn_id == "turn-first")))
    assert not row.thread_id, "an unsaved chat has no id yet"
    client = TestClient(app)
    r = client.post("/chat/turns/turn-first/thread", json={"thread_id": "chat-saved"})
    assert r.status_code == 200, r.text
    with session_scope(p.engine) as db:
        (row,) = list(db.exec(select(ToolInvocation).where(ToolInvocation.turn_id == "turn-first")))
    assert row.thread_id == "chat-saved"
    assert [x["target"] for x in _rows(_changes(client, "turn-first", thread="chat-saved"))] == ["first.txt"]


@pytest.mark.asyncio
async def test_a_run_delivered_into_the_chat_is_listed_by_its_session_id(tmp_path):
    from tests.test_leap40a_day_changes import _local_utc, _run, _write
    from iron_jarvis.settings import records_day as RD

    app, p, ws = _app(tmp_path)
    run = _run(p, "Tidy the notes", at=_local_utc(RD.today_local(), 9, 0), ws=ws)
    w = await _write(p, ws, run, "tidy.txt", "tidied\n")
    body = await asyncio.to_thread(_changes, TestClient(app), thread=None, session=run)
    (row,) = _rows(body)
    assert row["id"] == w and body["groups"][0]["source"]["kind"] == "run", body


@pytest.mark.asyncio
async def test_a_call_a_restart_cut_off_stays_under_its_reply(tmp_path, monkeypatch):
    """The intent written before the call carries the reply's stamp, and the
    boot reconcile copies it onto the row it writes: a change the dead call
    kept is still on the reply's line, so its Undo all is all."""
    from dataclasses import replace

    import iron_jarvis.tools.registry as registry_mod
    from iron_jarvis.core.models import ToolIntent
    from tests.test_north_star_undo_before_v1504 import BIG, NEW, _client, _die_mid_call, _Gate, _setup, _SlowWrite

    tool = _SlowWrite()
    tool.gate = _Gate(write_first=True)
    p, perms, ws, ctx = _setup(tmp_path, tool)
    ctx = replace(ctx, turn_id="turn-cut-off", thread_id=THREAD)
    target = ws / "ledger.txt"
    target.write_text(BIG, encoding="utf-8")
    await _die_mid_call(tool, p, perms, ctx, {"path": "ledger.txt", "content": NEW}, monkeypatch)
    tool.gate.release.set()
    with session_scope(p.engine) as db:
        (intent,) = list(db.exec(select(ToolIntent)))
        assert (intent.turn_id, intent.thread_id) == ("turn-cut-off", THREAD), "the intent carries the stamp"
    assert registry_mod.reconcile_interrupted_tool_calls(p.engine) == 1
    client = _client(p)
    body = await asyncio.to_thread(_changes, client, "turn-cut-off")
    (row,) = _rows(body)
    assert row["id"] == intent.id and row["target"] == "ledger.txt" and row["state"] == "can", row
    r = await asyncio.to_thread(client.post, "/changes/undo", json={"action_ids": [row["id"]]})
    assert r.status_code == 200 and [x["id"] for x in r.json()["reverted"]] == [row["id"]], r.text
    assert target.read_text(encoding="utf-8") == BIG


def test_the_route_refuses_what_it_cannot_answer_in_words(tmp_path):
    app, _p, _ws = _app(tmp_path)
    client = TestClient(app)
    assert client.get("/changes").status_code == 422
    many = [("turn_id", f"t{i}") for i in range(21)]
    r = client.get("/changes", params=many)
    assert r.status_code == 422 and "20" in r.json()["detail"], r.text
    r = client.get("/changes", params=[("turn_id", "x" * 201)])
    assert r.status_code == 422


def test_the_older_replys_window_cuts_each_turn_id_as_a_stamp_is_cut(tmp_path, monkeypatch):
    """40-b review: ``POST /chat/changes`` takes at most 20 turn ids, each
    cut to the stamp's length (a row never holds more of it)."""
    from iron_jarvis.daemon.routes import chat_changes as CC
    from iron_jarvis.settings import records_day as RD

    seen: list = []

    def rows(engine, lo, hi, session=CC.CHAT_SESSION, own_turns=None):
        seen.append(own_turns)
        return []

    monkeypatch.setattr(CC, "_journal_rows", rows)
    app, _p, _ws = _app(tmp_path)
    r = TestClient(app).post("/chat/changes", json={"since": "2000-01-01T00:00:00Z", "turn_ids": ["t" * 5000, " u "]})
    assert r.status_code == 200, r.text
    assert seen == [sorted({"t" * RD.TURN_ID_CHARS, "u"})], [len(x) for x in seen[0]]


# --------------------------------------------------------------------------- #
# The columns: additive, old rows readable, indexes beside start-up.
# --------------------------------------------------------------------------- #


def _index_names(engine) -> set[str]:
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'"))}


def test_the_columns_are_additive_and_their_indexes_are_built_beside_start_up(tmp_path):
    from iron_jarvis.core.db import TURN_STAMP_INDEXES, ensure_turn_stamp_indexes

    db_path = tmp_path / "old.db"
    engine = make_engine(str(db_path))
    init_db(engine)
    with session_scope(engine) as db:
        old = ToolInvocation(session_id="chat", agent_run_id="chat", tool="write_file", ok=True, output="old")
        db.add(old)
        db.commit()
        old_id = old.id
    # The database as an older version left it: no stamp columns, no indexes.
    with engine.begin() as conn:
        for name, _table, _col in TURN_STAMP_INDEXES:
            conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
        conn.execute(text("ALTER TABLE toolinvocation DROP COLUMN turn_id"))
        conn.execute(text("ALTER TABLE toolinvocation DROP COLUMN thread_id"))
    engine.dispose()

    engine = make_engine(str(db_path))
    init_db(engine)  # start-up: the columns come back, the old row reads
    with session_scope(engine) as db:
        row = db.get(ToolInvocation, old_id)
        assert row is not None and row.output == "old" and row.turn_id is None and row.thread_id is None
    names = {n for n, _t, _c in TURN_STAMP_INDEXES}
    assert names == {"ix_toolinvocation_turn_id", "ix_toolinvocation_thread_id"}
    assert not (names & _index_names(engine)), "start-up never builds them: a large table would hold it up"

    assert sorted(ensure_turn_stamp_indexes(engine)) == sorted(names)
    assert names <= _index_names(engine)
    with engine.connect() as conn:
        sql = {r[0]: r[1] for r in conn.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'index'"))}
        plan = " ".join(
            str(r) for r in conn.execute(
                text("EXPLAIN QUERY PLAN SELECT id FROM toolinvocation WHERE turn_id IN ('a', 'b')")
            )
        )
    assert all("IS NOT NULL" in sql[n] for n in names), "partial: only stamped rows are indexed"
    assert "ix_toolinvocation_turn_id" in plan, plan
    assert ensure_turn_stamp_indexes(engine) == [], "built once"
    engine.dispose()


def test_the_daemon_builds_the_indexes_off_the_loop_after_it_starts(tmp_path, monkeypatch):
    import functools
    import threading

    from iron_jarvis.core import db as core_db

    seen: list[str] = []
    real_to_thread = asyncio.to_thread
    real_ensure = core_db.ensure_turn_stamp_indexes
    built = threading.Event()

    @functools.wraps(real_ensure)
    def ensure(engine):
        try:
            return real_ensure(engine)
        finally:
            built.set()

    async def watch(fn, *a, **kw):
        if getattr(fn, "__name__", "") == "ensure_turn_stamp_indexes":
            seen.append("off-loop")
        return await real_to_thread(fn, *a, **kw)

    monkeypatch.setattr(core_db, "ensure_turn_stamp_indexes", ensure)
    monkeypatch.setattr(asyncio, "to_thread", watch)
    app = create_app(str(tmp_path / "home"))
    engine = app.state.platform.engine
    assert not ({"ix_toolinvocation_turn_id"} & _index_names(engine))
    with TestClient(app):
        # Waits for the build itself (the boot step queues behind the other
        # start-up work); only a red run reaches the bound.
        assert built.wait(60), "the daemon never built the reply-stamp indexes"
    assert seen == ["off-loop"], seen
    assert "ix_toolinvocation_turn_id" in _index_names(engine)
    assert core_db.ensure_turn_stamp_indexes(engine) == []


# --------------------------------------------------------------------------- #
# The risk door: its resolver still answers only for its own turn.
# --------------------------------------------------------------------------- #


def _ctx(tmp_path, turn: str, *, cannot_ask: bool = False) -> ToolContext:
    return ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat", config=None,  # type: ignore[arg-type]
                       event_bus=None, engine=None, turn_id=turn, cannot_ask=cannot_ask)  # type: ignore[arg-type]


def test_the_risk_doors_resolver_still_answers_only_its_own_turn(tmp_path):
    mine = object()
    sidebar = object()

    def resolver(*_a, **_k):
        return mine

    risk_door.register_turn("turn-page", resolver)
    try:
        assert risk_door.resolver_for(_ctx(tmp_path, "turn-page"), sidebar) is resolver
        assert risk_door.resolver_for(_ctx(tmp_path, "turn-other"), sidebar) is sidebar
        assert risk_door.resolver_for(_ctx(tmp_path, ""), sidebar) is sidebar
        assert risk_door.resolver_for(_ctx(tmp_path, "turn-page", cannot_ask=True), sidebar) is None
    finally:
        risk_door.unregister_turn("turn-page", resolver)
    assert "turn-page" not in risk_door.registered_turns()
