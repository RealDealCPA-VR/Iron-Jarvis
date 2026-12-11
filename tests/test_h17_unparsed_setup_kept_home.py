"""H-17 (fixes H-14's "NOT YET AUDITED" readers): a chat whose saved setup
cannot be parsed is kept on this PC everywhere.

H-14 read a chat's Local only FAIL CLOSED in the chat lanes and every door
that starts work, but the other direct readers of
``egress.setup_says_local_only`` read a saved setup that cannot be parsed as
"not Local only". So a Local only chat whose saved setup was damaged could be
handed to another computer, sent to a model to try it, pointed to (@) from a
cloud turn, recapped by a cloud model, recalled into a cloud turn, or handed
to an agent run on the default model.

H-17 closes the kind: ``egress.setup_local_only_read`` (None for a setup
that cannot be parsed) and ``egress.setup_local_only_or_unread`` (True for
it), and ``egress.local_only_thread_ids`` holds such a chat. Every reader
where "not Local only" would let the chat's words leave reads one of them.

Each test saves a Local only chat whose ``setup_json`` is cut off (written
straight to the row: the page's save cleans a setup, so only a damaged
database holds one), then goes through the real door with a stand-in model
or computer that records what it was sent: nothing of that chat reaches it.
No test reaches a real model, another computer or GitHub.

The readers kept on the lenient read (each only marks, or already fails
closed before it) are listed in docs/rules/providers.md (H-17's entry).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.providers import egress

#: A Local only chat's saved setup, cut off mid-write: it cannot be parsed.
DAMAGED = '{"local_only": true, "provider": "ollama", "model": "qwen3:8b", "workspace_dir": "C:/w'
#: The same, cut off BEFORE its "local_only" (the store's own filter must
#: still read it).
DAMAGED_EARLY = '{"provider": "ollama", "mod'
SECRET = "PRIVATE-FIGURES-42"


def _damage(engine: Any, tid: str, raw: str = DAMAGED) -> None:
    """Write *raw* as the chat's saved setup, keeping ``updated_at``."""
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, tid)
        stamp = row.updated_at
        row.setup_json = raw
        row.updated_at = stamp
        db.add(row)
        db.commit()


def _new_chat(engine: Any, setup_json: str, *, text: str = SECRET, title: str = "Budget talk",
              project_id: "str | None" = None) -> str:
    with session_scope(engine) as db:
        r = ChatThreadRecord(
            title=title, setup_json=setup_json, project_id=project_id,
            messages_json=json.dumps([{"role": "user", "content": text},
                                      {"role": "assistant", "content": "noted"}]),
        )
        db.add(r)
        db.commit()
        return r.id


# --------------------------------------------------------------------------- #
# the two readers
# --------------------------------------------------------------------------- #


def test_the_fail_closed_readers_say_unread_for_a_setup_that_cannot_be_parsed():
    assert egress.setup_local_only_read(DAMAGED) is None
    assert egress.setup_local_only_read(DAMAGED_EARLY) is None
    assert egress.setup_local_only_or_unread(DAMAGED) is True
    # Not damaged: exactly the old reading.
    assert egress.setup_local_only_read('{"local_only": true}') is True
    assert egress.setup_local_only_read('{"local_only_holds": ["microsoft_365"]}') is True
    assert egress.setup_local_only_read('{"provider": "ollama"}') is False
    assert egress.setup_local_only_read("") is False and egress.setup_local_only_read(None) is False
    assert egress.setup_local_only_or_unread("  ") is False


def test_the_local_only_set_holds_a_chat_whose_setup_cannot_be_parsed(tmp_path):
    from iron_jarvis.daemon.app import create_app

    engine = create_app(str(tmp_path)).state.platform.engine
    lo = _new_chat(engine, '{"local_only": true}')
    cut = _new_chat(engine, DAMAGED)
    early = _new_chat(engine, DAMAGED_EARLY)
    plain = _new_chat(engine, '{"provider": "ollama"}')
    empty = _new_chat(engine, "")
    got = egress.local_only_thread_ids(engine)
    assert got is not None and {lo, cut, early} <= got, got
    assert plain not in got and empty not in got


# --------------------------------------------------------------------------- #
# recall into a turn that leaves this PC (memory/fabric) and history search
# --------------------------------------------------------------------------- #


class _Index:
    """A stand-in search index: every query finds both chats."""

    mode = "fts"

    def __init__(self, hits, engine=None):
        self.hits, self.engine = hits, engine

    def search(self, query, **kw):
        return list(self.hits)


def _hit(tid: str, text: str):
    from iron_jarvis.search.models import SearchHit

    return SearchHit(kind="chat", ref=tid, thread_id=tid, title="t", snippet=text, score=1.0)


@pytest.mark.parametrize("raw", [DAMAGED, DAMAGED_EARLY])
def test_recall_never_hands_a_chat_whose_setup_cannot_be_parsed_to_a_turn_off_this_pc(tmp_path, raw):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.search.tools import HistorySearchTool

    platform = create_app(str(tmp_path)).state.platform
    cut = _new_chat(platform.engine, raw)
    plain = _new_chat(platform.engine, "", text="public talk")
    hits = [_hit(cut, SECRET), _hit(plain, "public talk")]
    platform.fabric._search = _Index(hits)
    # Recall (fabric) into a turn that is not Local only.
    assert [h.ref for h in platform.fabric._chats("figures", 5)] == [plain]
    # A Local only turn on this PC still recalls it (nothing leaves).
    with egress.local_only_scope(True):
        assert [h.ref for h in platform.fabric._chats("figures", 5)] == [cut, plain]
    # The history search tool hands the model nothing of it.
    out = asyncio.run(HistorySearchTool(_Index(hits, engine=platform.engine)).execute(
        {"query": "figures"}, SimpleNamespace()))
    assert SECRET not in out.output and out.data["count"] == 1


# --------------------------------------------------------------------------- #
# @ a chat from a cloud turn (daemon/chat_refs), through the POST lane
# --------------------------------------------------------------------------- #


def test_a_chat_pointed_to_from_a_cloud_turn_keeps_its_text_home(tmp_path, monkeypatch):
    from iron_jarvis.daemon import chat_refs
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.chat_turn import run_chat_turn
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.providers.adapters.base import LLMResponse
    from iron_jarvis.providers.router import RouteResult

    app = create_app(str(tmp_path))
    platform = app.state.platform
    cut = _new_chat(platform.engine, DAMAGED)
    sent: list[str] = []

    async def cloud(**kw):
        # A stand-in cloud model: records every word it was sent.
        sent.append(str(kw.get("system") or "") + "\n".join(str(getattr(m, "content", m)) for m in kw.get("messages") or []))
        return RouteResult(LLMResponse(text="ok", tool_calls=[], usage={}), "claude-cli", "sonnet")

    monkeypatch.setattr(platform.router, "complete", cloud)
    monkeypatch.setattr(platform.config, "default_provider", "claude-cli")
    out = asyncio.run(run_chat_turn(platform, {}, ChatBody(
        messages=[{"role": "user", "content": "what did we decide in that chat?"}], thread_refs=[cut],
    )))
    assert sent, "the stand-in model was asked"
    assert not any(SECRET in s for s in sent), "nothing of that chat reached the cloud model"
    assert any("Local only could not be read" in s for s in sent)
    (row,) = out["thread_refs"]
    assert row["note"] == chat_refs.NOTE_LOCAL_ONLY_UNREAD and row["chars"] == 0


# --------------------------------------------------------------------------- #
# hand a chat to another computer (agents/hand_over), through POST /peers
# --------------------------------------------------------------------------- #


async def test_a_chat_whose_setup_cannot_be_parsed_is_not_handed_to_a_computer_off_the_network(tmp_path, lan):
    from iron_jarvis.agents import hand_over as HO
    from iron_jarvis.daemon.auth import PEER_HAND_OVER_PATH
    from iron_jarvis.peers.models import PeerRecord
    from tests.test_next_leaps_41c_hand_over import A_HOST, B_HOST, FIRST, _chat_lines, _client, _pair, _records, _save_chat, _two

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    tid = _save_chat(a, _chat_lines(6, []), local_only=True)
    _damage(a.state.platform.engine, tid)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        with session_scope(a.state.platform.engine) as db:
            peer = db.exec(select(PeerRecord).where(PeerRecord.name == "desk")).one()
            peer.address = "http://203.0.113.7:8787"
            db.add(peer)
            db.commit()
        before = len(net.calls)
        r = await ca.post("/peers/desk/hand-over", json={"thread_id": tid})
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == HO.local_only_unread_words("desk")
        assert r.json()["detail"].startswith("Whether this chat is Local only could not be read")
        went = [c for c in net.calls[before:] if not c["url"].startswith(f"http://{A_HOST}/")
                and (PEER_HAND_OVER_PATH in c["url"] or FIRST.encode() in c["body"])]
        assert went == [], "nothing of the chat left this computer"
        assert _records(a) == []


# --------------------------------------------------------------------------- #
# try a model on the chat (fleet/try_model), through POST /chat/threads/{id}/try-model
# --------------------------------------------------------------------------- #


async def test_a_model_is_not_tried_on_a_chat_whose_setup_cannot_be_parsed(wired):
    from iron_jarvis.fleet import try_model as T
    from tests.test_next_leaps_43d_try import QWEN, _client as try_client, _save_chat as try_chat

    app, platform, d, tried, own, seen, routed = wired
    tid = try_chat(platform, setup={"provider": "ollama", "model": "llama3.2:latest", "local_only": True})
    _damage(platform.engine, tid)
    async with try_client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
    assert r.status_code == 503, r.text
    assert r.json()["detail"] == egress.LOCAL_ONLY_UNREAD_START_WORDS
    assert tried.calls == [] and own.calls == [] and routed == []
    assert T.manager_for(d).running() is None


# --------------------------------------------------------------------------- #
# recap (workmap/recap): the pass, and the look right before the call
# --------------------------------------------------------------------------- #


def test_a_recap_pass_never_sends_a_chat_whose_setup_cannot_be_parsed_to_a_model_off_the_network(scene, monkeypatch):
    from iron_jarvis.workmap import recap as R
    from tests.test_work_recaps_v1492 import TALK, _recap, _talk

    ref = _talk(scene, "Away", setup={"local_only": True})
    scene.wm.refresh(force=True)
    _damage(scene.engine, ref)
    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: False)
    # The pass's own pick passes it over (no job is made for a model off
    # this network), before the look right before a call is ever reached.
    job, _stats = R.next_job(scene.platform)
    assert job is None, job
    assert _recap(scene, ref).reason == R.WHY_LOCAL_ONLY_UNREAD
    asyncio.run(R.pass_once(scene.platform))
    assert scene.calls == [], "the cloud model was never asked"
    assert _recap(scene, ref).reason == R.WHY_LOCAL_ONLY_UNREAD
    assert not any(TALK[0][1] in json.dumps(c, default=str) for c in scene.calls)


def test_a_recap_whose_setup_was_damaged_after_it_was_picked_is_not_sent(scene, monkeypatch):
    from iron_jarvis.workmap import recap as R
    from tests.test_work_recaps_v1492 import _recap, _talk

    ref = _talk(scene, "Away")  # an ordinary chat when it is picked
    scene.wm.refresh(force=True)
    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: False)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.ref == ref and job.local_only is False
    _damage(scene.engine, ref)  # damaged between the pick and the call
    out = asyncio.run(R.write_one(scene.platform, job))
    assert scene.calls == [], "the cloud model was never asked"
    assert out["reason"] == R.WHY_LOCAL_ONLY_UNREAD
    assert _recap(scene, ref).reason == R.WHY_LOCAL_ONLY_UNREAD


# --------------------------------------------------------------------------- #
# a turn that hands off to an agent run (daemon/chat_hand_off)
# --------------------------------------------------------------------------- #


async def test_a_hand_off_from_a_chat_whose_setup_cannot_be_read_starts_no_run(tmp_path):
    from iron_jarvis.daemon import chat_hand_off as CH
    from tests.test_fourth_review_hand_off_unwatched_v1536 import (
        LOOKUP, REASON, _app, _body, _chat, _record_starts, _rows, _settled, _unwatched,
    )

    app = _app(tmp_path)
    started = _record_starts(app)
    tid = await _chat(app, "ho-17", {"tools": [LOOKUP], "local_only": True})

    async def damaged():
        # The chat's saved setup is damaged while the reply runs.
        _damage(app.state.platform.engine, tid)

    await _unwatched(app, _body("ho-17", tid), before_end=damaged)
    [line] = await _settled(app, tid, "ho-17")
    assert _rows(app) == [] and started == [], "no run started (it would run on the default model)"
    assert line["content"] == CH.REFUSED_LEAD + egress.LOCAL_ONLY_UNREAD_START_WORDS
    assert line["handOff"] == CH.NOT_STARTED and line["escalated"] == REASON


def test_a_failed_read_of_the_stored_setup_is_not_read_as_an_ordinary_chat(tmp_path, monkeypatch):
    from iron_jarvis.daemon import chat_hand_off as CH
    from iron_jarvis.daemon.app import create_app

    engine = create_app(str(tmp_path)).state.platform.engine
    tid = _new_chat(engine, '{"local_only": true}')
    assert CH.stored_setup(engine, tid)[2] is True
    assert CH.stored_setup(engine, "no-such-chat")[2] is False
    _damage(engine, tid)
    assert CH.stored_setup(engine, tid)[2] is None

    def broken(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr("iron_jarvis.core.db.session_scope", broken)
    assert CH.stored_setup(engine, tid) == (None, None, None)


# --------------------------------------------------------------------------- #
# the readers that tell other work about a chat: the work map, a folder's
# recent chats and coding sessions, and the repeats a draft is written from
# --------------------------------------------------------------------------- #


def test_the_work_map_marks_a_chat_whose_setup_cannot_be_parsed_local_only(tmp_path):
    from iron_jarvis.core.models import Project
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.workmap import collect

    engine = create_app(str(tmp_path)).state.platform.engine
    folder = tmp_path / "proj"
    folder.mkdir()
    with session_scope(engine) as db:
        p = Project(name="Proj", root=str(folder))
        db.add(p)
        db.commit()
        pid = p.id
    cut = _new_chat(engine, DAMAGED, project_id=pid)
    with session_scope(engine) as db:
        cands, _complete = collect.thread_candidates(db, collect._project_roots(db), {})
        state = collect.live_state(db, [(collect.KIND_CHAT, cut)])
    (cand,) = [c for c in cands if c.ref == cut]
    assert "|1|" in cand.stamp, cand.stamp  # the stamp's Local only bit
    assert state[(collect.KIND_CHAT, cut)]["local_only"] is True


def test_a_folders_recent_chats_leave_out_a_chat_whose_setup_cannot_be_parsed(tmp_path):
    from iron_jarvis.core.models import Project
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.projects import recent_activity as RA

    engine = create_app(str(tmp_path)).state.platform.engine
    with session_scope(engine) as db:
        p = Project(name="Proj", root=str(tmp_path))
        db.add(p)
        db.commit()
        pid = p.id
    _new_chat(engine, DAMAGED, title="Hartley figures", project_id=pid)
    _new_chat(engine, "", title="Garden notes", project_id=pid)
    lines = [line for _when, line in RA.extra_entries(engine, pid)]
    assert any("Garden notes" in x for x in lines), lines
    assert not any("Hartley figures" in x for x in lines), lines


def test_a_coding_session_whose_setup_cannot_be_parsed_reads_local_only(tmp_path):
    from iron_jarvis.core.models import BUILD_SURFACE
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.projects import coding_sessions as CS

    engine = create_app(str(tmp_path)).state.platform.engine
    tid = _new_chat(engine, DAMAGED)
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.surface = BUILD_SURFACE
        db.add(row)
        db.commit()
    with session_scope(engine) as db:
        rows = CS._chat_code_rows(db, 50)
    (mine,) = [r for r in rows if r["id"] == tid]
    assert mine["local_only"] is True


def test_a_repeat_from_a_chat_whose_setup_cannot_be_parsed_is_kept_home():
    from iron_jarvis.learning import repeats as RP

    t0 = 1_800_000_000.0
    msgs = [
        {"role": "user", "content": "make the weekly report", "at": t0},
        {"role": "assistant", "content": "Done: report.xlsx", "at": t0 + 5},
    ]
    units = RP.chat_units(msgs, ref="c1", fallback_at=t0, since=0.0, setup_json=DAMAGED)
    assert units, "the chat's work is read"
    assert all(u.local_only for u, _files, _lines in units)
    plain = RP.chat_units(msgs, ref="c1", fallback_at=t0, since=0.0, setup_json='{"provider": "x"}')
    assert plain and not any(u.local_only for u, _files, _lines in plain)


# --------------------------------------------------------------------------- #
# the phone's save of such a chat (daemon/routes/chat PUT /chat/threads/{id})
# --------------------------------------------------------------------------- #


async def test_the_phone_cannot_save_a_chat_whose_setup_cannot_be_parsed_as_an_ordinary_chat(tmp_path):
    import httpx

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes.chat import PHONE_LOCAL_ONLY_WORDS
    from iron_jarvis.phone.context import as_phone

    app = create_app(str(tmp_path))
    engine = app.state.platform.engine
    tid = _new_chat(engine, DAMAGED)
    with session_scope(engine) as db:
        stamp = db.get(ChatThreadRecord, tid).updated_at
    body = {"messages": [{"role": "user", "content": SECRET}], "setup": {"provider": "ollama"}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        with as_phone("phone-1", "Pocket", True):
            r = await c.put(f"/chat/threads/{tid}", json=body)
    assert r.status_code == 403, r.text
    assert r.json()["detail"] == PHONE_LOCAL_ONLY_WORDS
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, tid)
        assert row.setup_json == DAMAGED and row.updated_at == stamp


# fixtures borrowed from the files that pin each door
from tests.test_next_leaps_41c_hand_over import _fresh, lan  # noqa: E402,F401
from tests.test_next_leaps_43d_try import server, wired  # noqa: E402,F401
from tests.test_work_recaps_v1492 import scene  # noqa: E402,F401
