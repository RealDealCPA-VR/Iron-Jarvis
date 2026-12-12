"""Next leaps 16-c (build-out plan R5.9, idea 16): search by meaning reaches
past chats and past work.

What must hold (docs/next-leaps/04-a-memory-that-compounds.md, phase 16-c):

* recall, Ctrl K (``/search/history`` and ``/search/all``), the
  ``history_search`` tool and "ask the record" (``work_history``) find an old
  chat, run or piece of work by what it was about, with no shared word;
* a hit found by meaning still passes the client wall and the Local only
  rule after it is found;
* the pass is bounded, pauses while a reply is written and carries on after
  a restart where it stopped;
* with search by meaning off nothing is embedded and every answer equals
  today's; the block pushed into a prompt unasked keeps its strict word rule;
* a vector whose source changed or is gone is never used;
* done: "the angry email about shipping" returns the right saved chat on a
  seeded history, with the REAL search model that comes with Iron Jarvis.

The stand-in search model below maps words to what they are about; nothing
leaves the test (no network, no provider key).
"""

from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import init_db, make_engine, search_index, session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.memory import meaning as M
from iron_jarvis.memory import meaning_history as MH
from iron_jarvis.memory.embeddings import CachingEmbedder, MockEmbedder, SwitchableEmbedder
from iron_jarvis.memory.fabric import MemoryFabric
from iron_jarvis.providers import egress
from iron_jarvis.search.tools import HistorySearchTool
from iron_jarvis.workmap import keys
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap import tools as WT
from iron_jarvis.workmap.clients import ClientRoot, names, store, wall
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkRecap

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

WHERE = "http://127.0.0.1:11434"
MODEL = "nomic-embed-text:latest"
QUERY = "the angry email about shipping"
ANGRY = "Customer furious: parcel delivery late again."
BREAD = "Bake bread with flour and water for the weekend."
AGENDA = "Please email the agenda for the Monday meeting."
ROOT = Path(__file__).resolve().parents[1]

A_ID = "client_00000000000a"
B_ID = "client_00000000000b"
A_DIR = r"D:\Work\Northwind"
B_DIR = r"D:\Work\Contoso"
PLAIN = r"C:\Users\Owner\Documents\Notes"


class Meaningful:
    """A stand-in SEARCH MODEL: words land by what they are about, so two
    texts that share no word but mean the same land together."""

    CONCEPTS = {
        "angry": 0, "furious": 0, "upset": 0, "rage": 0,
        "shipping": 1, "parcel": 1, "delivery": 1, "courier": 1, "package": 1,
        "late": 2, "delayed": 2,
        "bread": 3, "flour": 3, "bake": 3,
        "party": 4, "birthday": 4,
    }

    def __init__(self, model: str = MODEL, where: str = WHERE) -> None:
        self.model = model
        self.base_url = where
        self.calls: list[str] = []

    def embed(self, text: str) -> list[float]:
        self.calls.append(text)
        v = [0.0] * 8
        for w in re.findall(r"[a-z]+", text.lower()):
            if w in self.CONCEPTS:
                v[self.CONCEPTS[w]] += 1.0
        v[7] = 0.001  # never a zero vector
        return v


def _k(folder: str) -> str:
    return keys.folder_key(keys.home_folder(folder))


def _map() -> store.ClientMap:
    confirmed = [(A_ID, "Northwind", [A_DIR]), (B_ID, "Contoso", [B_DIR])]
    roots = tuple(ClientRoot(cid, name, _k(f), f) for cid, name, folders in confirmed for f in folders)
    return store.ClientMap(
        version=1, confirmed=roots, waiting=(),
        names={cid: (name, names.signature(name), ()) for cid, name, _f in confirmed},
        waiting_names={},
    )


@pytest.fixture()
def hist(tmp_path, monkeypatch):
    """A record with a search index, a fabric and the live search model,
    as the daemon wires them (the cache over the switch)."""
    MH._QUERIES.clear()
    MH._BASELINES.clear()
    MH._MATRICES.clear()
    engine = make_engine(tmp_path / "record.db")
    init_db(engine)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(store, "load_map", lambda engine: _map())
    model = Meaningful()
    sw = SwitchableEmbedder(model)
    emb = CachingEmbedder(sw, engine)
    index = search_index(engine)
    index.available()
    fabric = MemoryFabric(engine=engine, embedder=emb, search=index)
    platform = SimpleNamespace(engine=engine, embedder=emb,
                               config=SimpleNamespace(home=home, embedder_provider="auto"))
    s = SimpleNamespace(engine=engine, home=home, model=model, sw=sw, emb=emb, index=index, fabric=fabric,
                        p=platform, tmp=tmp_path)
    yield s
    engine.dispose()


def _thread(s, title: str, lines: list[str], *, folder: str = "", local_only: bool = False,
            hours_ago: float = 1.0) -> str:
    """A saved chat (its record, for the wall and Local only) and its
    messages in the history index (what search reads)."""
    setup: dict = {"workspace_dir": folder} if folder else {}
    if local_only:
        setup["local_only"] = True
    messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(lines)]
    with session_scope(s.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages),
                               setup_json=json.dumps(setup) if setup else "",
                               updated_at=utcnow() - timedelta(hours=hours_ago))
        db.add(rec)
        db.commit()
        tid = rec.id
    s.index.sync_thread(tid, "chat", title, "", messages)
    return tid


def _seed(s) -> dict[str, str]:
    return {
        "angry": _thread(s, "Monday", [ANGRY, "I am sorry to hear that."], hours_ago=5),
        "bread": _thread(s, "Weekend", [BREAD, "Sounds good."], hours_ago=3),
        "agenda": _thread(s, "Agenda", [AGENDA, "Sent it over."], hours_ago=1),
    }


def _drain(platform, **kw) -> int:
    done = 0
    for _ in range(20):
        got = MH.history_pass(platform, pause=lambda: False, **kw)
        done += got.get("embedded", 0)
        if not got.get("more"):
            return done
    raise AssertionError("the pass never finished")


def _vectors(engine) -> list[MH.MeaningVector]:
    with session_scope(engine) as db:
        return list(db.exec(select(MH.MeaningVector)))


def _chat_refs(hits) -> list[str]:
    return [h.ref for h in hits if h.source == "chats"]


# ---- 1. found with no shared word -------------------------------------------
def test_a_chat_is_found_with_no_shared_word(hist):
    s = hist
    t = _seed(s)
    assert not set(re.findall(r"[a-z]+", QUERY)) & set(re.findall(r"[a-z]+", ANGRY.lower()))
    before = s.fabric.recall(QUERY, k=5, sources=["chats"])
    assert t["angry"] not in _chat_refs(before)  # by words alone it is never found
    assert _drain(s.p) == 6
    after = s.fabric.recall(QUERY, k=5, sources=["chats"])
    assert _chat_refs(after)[0] == t["angry"], [(h.ref, h.score) for h in after]
    top = after[0]
    assert top.snippet.startswith("Customer furious") and 0.35 <= top.score <= 0.99
    assert t["bread"] not in _chat_refs(after)  # about something else: never "found by meaning"
    # The vectors are in their own table, never the 50,000-row cache.
    from iron_jarvis.memory.embedding_cache import EmbeddingRecord

    with session_scope(s.engine) as db:
        cached = {r.model for r in db.exec(select(EmbeddingRecord))}
    rows = _vectors(s.engine)
    assert len(rows) == 6 and {r.model for r in rows} == {MODEL} and all(r.dim == 8 for r in rows)
    assert ANGRY not in {r.sig for r in rows} and MH.sig_of(ANGRY) in {r.sig for r in rows}
    assert MODEL not in cached  # the pass never wrote the cache


def test_a_past_run_is_found_by_meaning_too(hist):
    from iron_jarvis.core.models import Session, SessionStatus

    s = hist
    with session_scope(s.engine) as db:
        run = Session(task="Answer the complaint from the courier company", status=SessionStatus.COMPLETED,
                      summary="Wrote back: the package was delayed by the storm.")
        other = Session(task="Plan the birthday party", status=SessionStatus.COMPLETED, summary="Booked a hall.")
        db.add(run)
        db.add(other)
        db.commit()
        db.refresh(run)
        db.refresh(other)
        s.index.sync_session(run)
        s.index.sync_session(other)
        rid, oid = run.id, other.id
    query = "that upset shipping thing"
    assert rid not in [h.ref for h in s.fabric.recall(query, k=5, sources=["sessions"])]
    _drain(s.p)
    got = [h.ref for h in s.fabric.recall(query, k=5, sources=["sessions"])]
    assert got and got[0] == rid and oid not in got


async def test_the_history_tool_finds_it_by_meaning(hist):
    s = hist
    t = _seed(s)
    tool = HistorySearchTool(s.index, s.emb)
    ctx = SimpleNamespace(session_id="chat", thread_id="")
    first = await tool.execute({"query": QUERY}, ctx)
    assert t["angry"] not in [h["ref"] for h in first.data["hits"]]
    _drain(s.p)
    got = await tool.execute({"query": QUERY}, ctx)
    assert got.ok and got.data["hits"][0]["ref"] == t["angry"], got.data["hits"]
    assert "Customer furious" in got.output


def test_ctrl_k_and_the_search_lanes_find_it_by_meaning(tmp_path):
    from iron_jarvis.daemon.app import create_app

    MH._MATRICES.clear()
    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    client = TestClient(app)
    index = d.search_index
    tid = "thread-angry"
    index.sync_thread(tid, "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    index.sync_thread("thread-bread", "chat", "Weekend", "", [{"role": "user", "content": BREAD}])
    words = client.get("/search/history", params={"q": QUERY}).json()
    assert tid not in [h["ref"] for h in words["hits"]]
    M.switch_of(p).switch(Meaningful())  # the owner's search model is live
    assert MH.history_pass(p, pause=lambda: False)["embedded"] == 2
    got = client.get("/search/history", params={"q": QUERY}).json()
    assert got["hits"] and got["hits"][0]["ref"] == tid and got["count"] == len(got["hits"])
    assert "position" in got["hits"][0]  # opens the chat at the message, like a keyword hit
    lane = client.get("/search/all", params={"q": QUERY}).json()
    assert lane["history"] and lane["history"][0]["ref"] == tid
    # Filters apply to a meaning hit as to any other.
    assert client.get("/search/history", params={"q": QUERY, "kind": "session"}).json()["hits"] == []
    assert client.get("/search/history", params={"q": QUERY, "project_id": "p-x"}).json()["hits"] == []


# ---- 2. found by meaning, still walled --------------------------------------
def test_a_local_only_chat_found_by_meaning_is_still_withheld(hist):
    s = hist
    private = _thread(s, "Private", [ANGRY], local_only=True)
    _drain(s.p)  # embedded by the model on this PC, as every chat is
    assert {r.ref for r in _vectors(s.engine)} == {private}
    assert private not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    with egress.local_only_scope(True):
        assert private in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))  # the control
    with egress.local_only_scope(True, allowed_once="anthropic"):
        assert private not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))


async def test_a_local_only_chat_is_withheld_from_the_history_tool_too(hist):
    s = hist
    private = _thread(s, "Private", [ANGRY], local_only=True)
    _drain(s.p)
    tool = HistorySearchTool(s.index, s.emb)
    ctx = SimpleNamespace(session_id="chat", thread_id="")
    got = await tool.execute({"query": QUERY}, ctx)
    assert private not in [h["ref"] for h in got.data["hits"]]
    with egress.local_only_scope(True):
        kept = await tool.execute({"query": QUERY}, ctx)
    assert private in [h["ref"] for h in kept.data["hits"]]


def test_another_clients_chat_found_by_meaning_is_still_withheld(hist):
    s = hist
    theirs = _thread(s, "Complaint", [ANGRY], folder=A_DIR)
    _drain(s.p)
    with wall.turn_scope(wall.turn_wall(s.engine, B_DIR, "what did we say about that?")):
        assert theirs not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    with wall.turn_scope(wall.turn_wall(s.engine, A_DIR, "what did we say about that?")):
        assert theirs in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))  # the control


# ---- 3. the pass: bounded, paused, carries on after a restart ---------------
def test_the_pass_is_bounded_and_carries_on_after_a_restart(tmp_path):
    from iron_jarvis.daemon.app import create_app

    home = str(tmp_path / "home")
    app = create_app(home)
    p, index = app.state.platform, app.state.d.search_index
    for n in range(250):
        index.sync_thread(f"t{n:03d}", "chat", f"Chat {n}", "",
                          [{"role": "user", "content": f"message number {n} about a late parcel"}])
    first_model = Meaningful()
    M.switch_of(p).switch(first_model)
    got = MH.history_pass(p, pause=lambda: False)
    assert got == {"embedded": 200, "more": True}
    seen = set(first_model.calls) - set(MH.BASELINE_TEXTS)
    assert len(seen) == 200
    p.engine.dispose()
    # A restart: a new daemon on the same home, the same model live again.
    app2 = create_app(home)
    p2 = app2.state.platform
    second_model = Meaningful()
    M.switch_of(p2).switch(second_model)
    assert MH.history_pass(p2, pause=lambda: False) == {"embedded": 50, "more": False}
    again = set(second_model.calls)
    assert len(again) == 50 and not again & seen  # nothing read twice
    assert MH.history_pass(p2, pause=lambda: False) == {"embedded": 0, "more": False}


def test_the_pass_stops_the_moment_a_reply_is_written(hist):
    s = hist
    _seed(s)
    stopped = MH.history_pass(s.p, pause=lambda: True)
    assert stopped == {"embedded": 0, "more": True, "skipped": M.REPLY_PAUSE}
    assert _vectors(s.engine) == []
    asks = iter([False, False, True])
    part = MH.history_pass(s.p, pause=lambda: next(asks))
    assert part["embedded"] == 2 and part["more"] is True and part["skipped"] == M.REPLY_PAUSE


def test_the_loops_own_pass_runs_it_and_waits_while_a_reply_is_written(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    d.search_index.sync_thread("t1", "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    M.switch_of(p).switch(Meaningful())
    monkeypatch.setattr(M, "replying", lambda: True)
    out = M.one_pass(d)
    assert _vectors(p.engine) == [] and out.get("history", {}).get("embedded", 0) == 0
    monkeypatch.setattr(M, "replying", lambda: False)
    out = M.one_pass(d)
    assert out["history"]["embedded"] == 1 and len(_vectors(p.engine)) == 1


def test_a_model_off_this_network_or_the_stand_in_embeds_nothing(hist):
    s = hist
    _seed(s)
    s.sw.switch(MockEmbedder())
    assert MH.history_pass(s.p, pause=lambda: False)["skipped"] == "off"
    s.sw.switch(Meaningful(MODEL, "https://far.example.com"))
    assert MH.history_pass(s.p, pause=lambda: False)["skipped"] in ("off", "not on this network")
    assert _vectors(s.engine) == []
    # A far model is never asked for a query either.
    far = s.sw.current()
    assert MH.similar_history(s.engine, s.emb, QUERY) == [] and far.calls == []


def test_a_refused_text_is_kept_empty_and_never_asked_again(hist):
    s = hist

    class Picky(Meaningful):
        def embed(self, text):
            if "furious" in text.lower():
                from iron_jarvis.memory.embeddings import EmbedderError

                raise EmbedderError("refused")
            return super().embed(text)

    model = Picky()
    s.sw.switch(model)
    _seed(s)
    got = MH.history_pass(s.p, pause=lambda: False)
    assert got["refused"] == 1 and got["embedded"] == 5 and got["more"] is False
    asked = len(model.calls)
    assert MH.history_pass(s.p, pause=lambda: False) == {"embedded": 0, "more": False}
    assert len(model.calls) == asked
    assert sorted(r.dim for r in _vectors(s.engine))[0] == 0


def test_a_model_that_does_not_answer_ends_the_pass(hist):
    s = hist

    class Down(Meaningful):
        def embed(self, text):
            from iron_jarvis.memory.embeddings import EmbedderError

            raise EmbedderError("connection refused")

    s.sw.switch(Down())
    _seed(s)
    assert MH.history_pass(s.p, pause=lambda: False) == {"embedded": 0, "more": False,
                                                        "skipped": M.NO_ANSWER}
    assert _vectors(s.engine) == []


# ---- 4. off: nothing embedded, answers as today -----------------------------
def _as_rows(hits) -> list[tuple]:
    return [(h.source, h.ref, round(h.score, 4), h.snippet) for h in hits]


def test_with_search_by_meaning_off_nothing_is_embedded_and_answers_are_todays(hist):
    s = hist
    _seed(s)
    s.sw.switch(MockEmbedder())
    for q in (QUERY, "agenda", "bread for the weekend"):
        assert _as_rows(s.fabric.recall(q, k=5)) == _as_rows(s.fabric.recall(q, k=5, meaning=False))
    assert MH.history_pass(s.p, pause=lambda: False)["skipped"] == "off"
    assert _vectors(s.engine) == []
    # Turned on, then off again: the vectors are there, and never used.
    s.sw.switch(Meaningful())
    _drain(s.p)
    assert _vectors(s.engine)
    s.sw.switch(MockEmbedder())
    for q in (QUERY, "agenda"):
        assert _as_rows(s.fabric.recall(q, k=5)) == _as_rows(s.fabric.recall(q, k=5, meaning=False))
    keyword = s.index.search(QUERY, limit=20)
    assert MH.blend(keyword, MH.similar_history(s.engine, s.emb, QUERY)) is keyword


def test_the_block_pushed_unasked_keeps_its_strict_word_rule(hist):
    s = hist
    t = _seed(s)
    _drain(s.p)
    assert t["angry"] in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    text, told = s.fabric.ground_with_hits(QUERY, k=5, sources=["chats"])
    assert "Customer furious" not in text and t["angry"] not in [h.ref for h, _ in told]


# ---- 5. a vector whose source changed or is gone is never used --------------
def test_a_changed_message_is_never_found_by_its_old_meaning(hist):
    s = hist
    t = _seed(s)
    _drain(s.p)
    s.index.sync_thread(t["angry"], "chat", "Monday",
                        "", [{"role": "user", "content": "Bake rye loaves with spelt flour tonight."},
                             {"role": "assistant", "content": "Sounds good."}])
    assert t["angry"] not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    # The pass reads both messages as they are now (the reply changed too:
    # "Sounds good." in place of "I am sorry to hear that.").
    assert _drain(s.p) == 2
    _rows_match_their_text(s.engine)
    assert t["angry"] in _chat_refs(s.fabric.recall("baking flour", k=5, sources=["chats"]))


def _rows_match_their_text(engine) -> None:
    """Every history row was made from the text its message has NOW."""
    from iron_jarvis.search.models import SearchDocRecord

    with session_scope(engine) as db:
        now = {(d.kind, d.ref, d.seq): MH.sig_of(d.text) for d in db.exec(select(SearchDocRecord))}
    rows = [r for r in _vectors(engine) if r.kind in MH.HISTORY_KINDS]
    stale = [(r.ref, r.seq) for r in rows if now.get((r.kind, r.ref, r.seq)) != r.sig]
    assert not stale, stale


def test_a_changed_reply_is_embedded_again_with_no_search_between(hist):
    s = hist
    t = _seed(s)
    _drain(s.p)
    assert t["bread"] not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    # The reply is written again; NOTHING asks before the next pass.
    s.index.sync_thread(t["bread"], "chat", "Weekend", "",
                        [{"role": "user", "content": BREAD},
                         {"role": "assistant", "content": "The customer is upset: the courier package is delayed."}])
    assert _drain(s.p) == 1
    _rows_match_their_text(s.engine)
    assert t["bread"] in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))


def test_a_live_window_that_moved_keeps_every_message_findable(hist):
    s = hist
    lines = [BREAD, "Sounds good to me.", ANGRY, "I am sorry to hear that."]
    tid = _thread(s, "Long", lines)
    _drain(s.p)
    # The two oldest leave the live window (chat_append.keep_older): they
    # become older messages, and every live message's position moves.
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(lines)]
    asked = len(s.model.calls)
    s.index.add_older(tid, "chat", "Long", "", msgs[:2], first=0)
    s.index.sync_thread(tid, "chat", "Long", "", msgs[2:])
    # Their text did not change: their vectors move with them (also from the
    # two positions that no longer exist), and the model is asked nothing.
    assert _drain(s.p) == 0 and len(s.model.calls) == asked
    _rows_match_their_text(s.engine)
    assert {(r.seq, r.sig) for r in _vectors(s.engine)} == {
        (-1, MH.sig_of(BREAD)), (-2, MH.sig_of("Sounds good to me.")),
        (0, MH.sig_of(ANGRY)), (1, MH.sig_of("I am sorry to hear that."))}
    hits = [h for h in s.fabric.recall(QUERY, k=5, sources=["chats"]) if h.ref == tid]
    assert hits and hits[0].snippet.startswith("Customer furious"), [(h.ref, h.snippet) for h in hits]


def _long_chat(n: int) -> list[str]:
    return [ANGRY if i == 50 else f"Line {i}: notes on the garden shed plan." for i in range(n)]


def test_a_long_chat_after_one_more_exchange_asks_the_model_only_for_the_new_messages(hist):
    """A chat past its live window: every exchange moves all 200 live
    messages one place. Only the two new texts go to the model."""
    s = hist
    lines = _long_chat(200)
    tid = _thread(s, "Long", lines)
    assert _drain(s.p) == 200
    asked = len(s.model.calls)
    lines += ["Bake bread with flour this weekend, please.", "Happy to bake the bread with you."]
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(lines)]
    s.index.add_older(tid, "chat", "Long", "", msgs[:2], first=0)
    s.index.sync_thread(tid, "chat", "Long", "", msgs[2:])
    got = MH.history_pass(s.p, pause=lambda: False)
    assert got == {"embedded": 2, "more": False, "moved": 200}, got
    assert sorted(s.model.calls[asked:]) == sorted(lines[200:])
    _rows_match_their_text(s.engine)
    assert len(_vectors(s.engine)) == 202
    hits = [h for h in s.fabric.recall(QUERY, k=5, sources=["chats"]) if h.ref == tid]
    assert hits and hits[0].snippet.startswith("Customer furious"), [(h.ref, h.snippet) for h in hits]


def test_messages_that_trade_places_keep_both_vectors(hist):
    """Each position's old row is the source of the other's move: every
    vector is read before any row is replaced, so neither is lost."""
    s = hist
    lines = [BREAD, ANGRY]
    msgs = [{"role": "user", "content": t} for t in lines]
    tid = _thread(s, "Swap", lines)
    assert _drain(s.p) == 2
    asked = len(s.model.calls)
    s.index.sync_thread(tid, "chat", "Swap", "", msgs[::-1])
    got = MH.history_pass(s.p, pause=lambda: False)
    assert got == {"embedded": 0, "more": False, "moved": 2}, got
    assert len(s.model.calls) == asked
    _rows_match_their_text(s.engine)
    assert {(r.seq, r.sig, r.dim) for r in _vectors(s.engine)} == {(0, MH.sig_of(ANGRY), 8), (1, MH.sig_of(BREAD), 8)}


def test_moves_are_bounded_and_nothing_is_sent_to_the_model_while_moves_wait(hist, monkeypatch):
    """At most MOVE_REFS chats a call; while more wait, the pass asks the
    model for nothing (a moved message would be read again otherwise)."""
    s = hist
    monkeypatch.setattr(MH, "MOVE_REFS", 1)
    chats = {}
    for title in ("One", "Two"):
        lines = [f"{title}: bake bread with flour today.", f"{title}: the parcel came late again."]
        chats[title] = (_thread(s, title, lines), lines)
    assert _drain(s.p) == 4
    asked = len(s.model.calls)
    for title, (tid, lines) in chats.items():
        s.index.sync_thread(tid, "chat", title, "", [{"role": "user", "content": t} for t in lines[::-1]])
    first = MH.history_pass(s.p, pause=lambda: False)
    assert first == {"embedded": 0, "more": True, "moved": 2}, first
    second = MH.history_pass(s.p, pause=lambda: False)
    assert second == {"embedded": 0, "more": False, "moved": 2}, second
    assert len(s.model.calls) == asked
    _rows_match_their_text(s.engine)


def test_the_loops_own_pass_moves_vectors_before_it_sweeps_gone_positions(tmp_path):
    """The loop sweeps gone sources FIRST on every pass: a position that no
    longer exists still lends its vector to the message that moved."""
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    lines = [BREAD, "Sounds good to me.", ANGRY, "I am sorry to hear that."]
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(lines)]
    d.search_index.sync_thread("t-long", "chat", "Long", "", msgs)
    model = Meaningful()
    M.switch_of(p).switch(model)
    assert MH.history_pass(p, pause=lambda: False)["embedded"] == 4
    d.search_index.add_older("t-long", "chat", "Long", "", msgs[:2], first=0)
    d.search_index.sync_thread("t-long", "chat", "Long", "", msgs[2:])
    asked = [c for c in model.calls if c in lines]
    out = M.one_pass(d)
    assert [c for c in model.calls if c in lines] == asked, out
    assert out["history"]["embedded"] == 0
    _rows_match_their_text(p.engine)
    assert len(_vectors(p.engine)) == 4


def test_a_doc_written_twice_under_one_position_is_embedded_once(hist):
    """Two docs under one (kind, ref, seq): the pass and the reader both take
    the newest, so the pass never embeds them in turn forever."""
    from iron_jarvis.search.models import SearchDocRecord

    s = hist
    with session_scope(s.engine) as db:
        for text in (BREAD, ANGRY):
            db.add(SearchDocRecord(kind="comm", thread_id="c1", ref="c1", seq=0, role="user", text=text,
                                   title="Phone", at=utcnow()))
        db.commit()
    assert _drain(s.p) == 1
    assert _drain(s.p) == 0
    assert [r.sig for r in _vectors(s.engine)] == [MH.sig_of(ANGRY)]
    assert [h.ref for h in MH.similar_history(s.engine, s.emb, QUERY)] == ["c1"]
    assert [r.sig for r in _vectors(s.engine)] == [MH.sig_of(ANGRY)]  # the reader dropped nothing


async def test_a_retitled_piece_and_a_changed_recap_are_embedded_again_with_no_search_between(record):
    s = record
    tid = _work_chat(s, "Weekend bread recipe", PLAIN)
    with session_scope(s.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT,
                         text="DONE: baked two loaves with rye flour",
                         source_updated=R.stamp_of(rec.updated_at)))
        db.commit()
    s.wm.refresh(force=True)
    _drain(s.p)
    with session_scope(s.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        rec.title = "Answer the furious courier"
        rec.updated_at = utcnow()
        db.add(rec)
        recap = db.get(WorkRecap, f"chat:{tid}")
        recap.text = "DONE: answered the upset customer about the delayed package"
        db.add(recap)
        db.commit()
    s.wm.refresh(force=True)
    assert _drain(s.p) == 2
    sigs = {r.kind: r.sig for r in _vectors(s.engine) if r.kind in MH.WORK_KINDS}
    assert sigs == {"work": MH.sig_of("Answer the furious courier"),
                    "recap": MH.sig_of("DONE: answered the upset customer about the delayed package")}


def test_a_deleted_chat_leaves_no_vector_while_the_model_does_not_answer(tmp_path, monkeypatch):
    """ON, the chosen model is down and memory rows wait to be read again
    (``reread_pass`` stops with NO_ANSWER, so the history pass is skipped):
    the deleted chat's vectors still go."""
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    d.search_index.sync_thread("t-gone", "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    d.search_index.sync_thread("t-kept", "chat", "Weekend", "", [{"role": "user", "content": BREAD}])
    M.switch_of(p).switch(Meaningful())
    assert MH.history_pass(p, pause=lambda: False)["embedded"] == 2
    assert M.state(p) == M.ON
    monkeypatch.setattr(M, "reread_pass", lambda _p: {"skipped": M.NO_ANSWER, "more": False})
    d.search_index.drop_thread("t-gone")
    out = M.one_pass(d)
    assert "history" not in out and out["swept"] == 1
    assert {r.ref for r in _vectors(p.engine)} == {"t-kept"}


def test_a_deleted_chat_leaves_no_vector_after_the_next_pass(hist):
    s = hist
    t = _seed(s)
    _drain(s.p)
    s.index.drop_thread(t["angry"])
    got = MH.history_pass(s.p, pause=lambda: False)
    assert got["swept"] == 2
    assert t["angry"] not in {r.ref for r in _vectors(s.engine)}


def test_vectors_of_a_model_switched_away_from_are_swept(hist):
    s = hist
    _seed(s)
    _drain(s.p)
    s.sw.switch(Meaningful("mxbai-embed-large"))
    got = MH.history_pass(s.p, pause=lambda: False)
    assert got["swept"] == 6 and got["embedded"] == 6
    assert {r.model for r in _vectors(s.engine)} == {"mxbai-embed-large"}


def test_the_caps_keep_the_newest(hist, monkeypatch):
    s = hist
    monkeypatch.setattr(MH, "HISTORY_MAX", 4)
    _seed(s)  # 6 messages; 4 kept, the newest
    _drain(s.p)
    MH.history_pass(s.p, pause=lambda: False)
    rows = _vectors(s.engine)
    assert len(rows) == 4
    with session_scope(s.engine) as db:
        from iron_jarvis.search.models import SearchDocRecord

        newest = sorted(db.exec(select(SearchDocRecord)), key=lambda r: r.at, reverse=True)[:4]
    assert {(r.ref, r.seq) for r in rows} == {(d.ref, d.seq) for d in newest}


# ---- 6. ask the record ------------------------------------------------------
@pytest.fixture()
def record(hist):
    s = hist
    s.wm = work_map(s.engine, s.home)
    s.tool = WT.WorkHistoryTool(s.p)
    return s


def _work_chat(s, title: str, folder: str, *, hours_ago: float = 1.0) -> str:
    setup = {"workspace_dir": folder}
    messages = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]
    with session_scope(s.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages), setup_json=json.dumps(setup),
                               updated_at=utcnow() - timedelta(hours=hours_ago))
        db.add(rec)
        db.commit()
        return rec.id


async def _ask(s, *, folder: str = PLAIN, words: str = "what did we do?", args=None):
    s.wm.refresh(force=True)
    with wall.turn_scope(wall.turn_wall(s.engine, folder, words)):
        return await s.tool.execute(dict(args or {}), SimpleNamespace(thread_id="", session_id="chat"))


def _titles(result) -> list[str]:
    return [r["title"] for r in (result.data or {}).get("rows", [])]


async def test_ask_the_record_finds_work_by_what_it_was_about(record):
    s = record
    _work_chat(s, "Reply to the furious courier complaint", PLAIN, hours_ago=3)
    _work_chat(s, "Weekend bread recipe", PLAIN, hours_ago=1)
    s.wm.refresh(force=True)
    before = await _ask(s, args={"query": "upset shipping"})
    assert _titles(before) == []  # no shared word
    _drain(s.p)
    got = await _ask(s, args={"query": "upset shipping"})
    assert _titles(got) == ["Reply to the furious courier complaint"]


async def test_a_recap_found_by_meaning_counts_only_where_the_turn_may_read_it(record):
    s = record
    tid = _work_chat(s, "Monday follow ups", PLAIN)
    with session_scope(s.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        db.add(WorkRecap(id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT,
                         text="DONE: answered the furious courier about the delayed package",
                         source_updated=R.stamp_of(rec.updated_at)))
        db.commit()
    s.wm.refresh(force=True)
    _drain(s.p)
    assert {r.kind for r in _vectors(s.engine)} >= {"work", "recap"}
    here = await _ask(s, folder=PLAIN, args={"query": "upset shipping"})
    assert _titles(here) == ["Monday follow ups"]
    there = await _ask(s, folder=r"C:\Users\Owner\Downloads", args={"query": "upset shipping"})
    assert _titles(there) == []  # its recap is not this turn's to read: no match by it


async def test_local_only_work_found_by_meaning_is_still_withheld(record):
    s = record
    with session_scope(s.engine) as db:
        rec = ChatThreadRecord(title="Answer the furious courier", messages_json=json.dumps(
            [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]),
                               setup_json=json.dumps({"workspace_dir": PLAIN, "local_only": True}))
        db.add(rec)
        db.commit()
    s.wm.refresh(force=True)
    _drain(s.p)
    got = await _ask(s, args={"query": "upset shipping"})
    assert _titles(got) == []
    with egress.local_only_scope(True):
        kept = await _ask(s, args={"query": "upset shipping"})
    assert _titles(kept) == ["Answer the furious courier"]  # the control


async def test_another_clients_work_found_by_meaning_is_still_withheld(record):
    s = record
    _work_chat(s, "Answer the furious courier", A_DIR)
    s.wm.refresh(force=True)
    _drain(s.p)
    got = await _ask(s, folder=B_DIR, words="what did we do?", args={"query": "upset shipping"})
    assert _titles(got) == [] and got.data["held_back"] >= 1
    mine = await _ask(s, folder=A_DIR, words="what did we do?", args={"query": "upset shipping"})
    assert _titles(mine) == ["Answer the furious courier"]  # the control


async def test_a_retitled_piece_is_never_found_by_its_old_title(record):
    s = record
    tid = _work_chat(s, "Answer the furious courier", PLAIN)
    s.wm.refresh(force=True)
    _drain(s.p)
    with session_scope(s.engine) as db:
        rec = db.get(ChatThreadRecord, tid)
        rec.title = "Weekend bread recipe"
        rec.updated_at = utcnow()
        db.add(rec)
        db.commit()
    got = await _ask(s, args={"query": "upset shipping"})
    assert _titles(got) == []
    assert all(r.sig != MH.sig_of("Answer the furious courier") for r in _vectors(s.engine))


# ---- 7. done: the real search model, a seeded history -----------------------
def _real_model_dir() -> "Path | None":
    from iron_jarvis import meaning_model as mm

    for raw in (os.environ.get(mm.ENV), str(ROOT / "desktop" / "resources" / "meaning-model")):
        if raw and mm.present(raw):
            return Path(raw)
    return None


def test_done_the_angry_email_about_shipping_finds_the_saved_chat(hist):
    from iron_jarvis import meaning_model as mm
    from iron_jarvis.memory.builtin_embedder import BuiltinEmbedder

    found = _real_model_dir()
    if found is None:
        if os.environ.get("CI"):
            pytest.fail("the search model that comes with Iron Jarvis was not fetched before the suite")
        pytest.skip("not fetched on this PC: uv run python scripts/fetch_meaning_model.py")
    assert mm.verify(found)
    s = hist
    s.sw.switch(BuiltinEmbedder(found, watch=False))
    t = {
        "angry": _thread(s, "Monday", [ANGRY], hours_ago=9),
        "party": _thread(s, "Saturday", ["Let's plan the birthday party for Saturday."], hours_ago=8),
        "tests": _thread(s, "Parser", ["Can you fix the failing unit test in the parser?"], hours_ago=7),
        "slides": _thread(s, "Slides", ["Please send the slides to Sam by Friday."], hours_ago=6),
        "heater": _thread(s, "Heater", ["Write a polite reply to the landlord about the broken heater."],
                          hours_ago=5),
        "short": _thread(s, "Short", ["ok", "thanks, that works"], hours_ago=4),
    }
    assert t["angry"] not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    _drain(s.p)
    got = _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    assert got and got[0] == t["angry"], got
    assert not {t["party"], t["tests"], t["short"]} & set(got)


# ---- 8. every door that asks by meaning is a known one ----------------------
SRC = ROOT / "src" / "iron_jarvis"
#: Who reads past chats and work by meaning, and how its hits are kept in
#: bounds after they are found.
MEANING_DOORS = {
    "memory/fabric.py": "the turn's Local only rule and client wall (recall, the Memory page)",
    "search/tools.py": "the turn's Local only rule and client wall (history_search)",
    "daemon/routes/search.py": "the owner's own screen (Ctrl K)",
    "search/unified.py": "the owner's own screen (/search/all)",
    "workmap/lookup.py": "the one reader's wall, asked again (work_history)",
}


def test_every_door_that_asks_by_meaning_is_a_known_one():
    rx = re.compile(r"\b(?:similar_history|history_hits|work_matches)\b")
    found = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel == "memory/meaning_history.py":
            continue  # the definitions
        if rx.search(path.read_text(encoding="utf-8").replace("\r\n", "\n")):
            found.add(rel)
    assert found == set(MEANING_DOORS), found
    # The block pushed into a prompt unasked never reads by meaning.
    for rel in ("workmap/block.py", "daemon/chat_turn.py", "agents/runtime.py"):
        assert "meaning_history" not in (SRC / rel).read_text(encoding="utf-8"), rel


def test_a_message_too_short_to_mean_anything_is_never_embedded(hist):
    s = hist
    _thread(s, "Short", ["ok", "thanks!", ANGRY])
    assert _drain(s.p) == 1
    assert [r.seq for r in _vectors(s.engine)] == [2]
    assert not {"ok", "thanks!"} & set(s.model.calls)


async def test_the_tools_ask_by_meaning_off_the_event_loop(hist, monkeypatch):
    """Recall and history_search may embed the query and read the vectors:
    never on the event loop."""
    import threading

    from iron_jarvis.memory.recall import RecallTool

    s = hist
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}
    real = s.fabric.recall

    def recall(*a, **k):
        seen["recall"] = threading.get_ident()
        return real(*a, **k)

    s.fabric.recall = recall
    ctx = SimpleNamespace(session_id="chat", thread_id="", agent_run_id="chat")
    got = await RecallTool(s.fabric).execute({"query": QUERY}, ctx)
    assert got.ok and seen["recall"] != loop_thread
    real_similar = MH.similar_history

    def similar(*a, **k):
        seen["similar"] = threading.get_ident()
        return real_similar(*a, **k)

    monkeypatch.setattr(MH, "similar_history", similar)
    await HistorySearchTool(s.index, s.emb).execute({"query": QUERY}, ctx)
    assert seen["similar"] != loop_thread


def test_a_deleted_chat_leaves_no_vector_while_search_by_meaning_is_off(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    d.search_index.sync_thread("t-gone", "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    d.search_index.sync_thread("t-kept", "chat", "Weekend", "", [{"role": "user", "content": BREAD}])
    M.switch_of(p).switch(Meaningful())
    assert MH.history_pass(p, pause=lambda: False)["embedded"] == 2
    M.switch_of(p).switch(MockEmbedder())  # off again
    monkeypatch.setattr(M, "look_is_due", lambda *_a: False)
    monkeypatch.setattr(M, "negligible_on", lambda *_a, **_k: None)
    assert M.state(p) == M.OFF
    d.search_index.drop_thread("t-gone")
    out = M.one_pass(d)
    assert out["swept"] == 1 and "history" not in out
    assert {r.ref for r in _vectors(p.engine)} == {"t-kept"}  # nothing embedded, nothing else dropped


# ---- review 3: a shifted chat between two passes, and the cost of a pass ----
def _shift(s, tid: str, lines: list[str], title: str = "Long") -> None:
    """One more exchange in a chat past its live window: the two oldest
    become older messages and every live position moves by two."""
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(lines)]
    s.index.add_older(tid, "chat", title, "", msgs[:2], first=0)
    s.index.sync_thread(tid, "chat", title, "", msgs[2:])


def test_a_long_chat_just_shifted_is_found_before_the_pass_which_asks_only_for_the_new_text(hist):
    """Between one more exchange and the next pass (up to an hour away), a
    search still finds the moved message, answers with where it is NOW and
    deletes no row; the pass then asks the model for the two new texts only."""
    s = hist
    lines = _long_chat(200)
    tid = _thread(s, "Long", lines)
    assert _drain(s.p) == 200
    lines += ["Bake bread with flour this weekend, please.", "Happy to bake the bread with you."]
    _shift(s, tid, lines)
    hits = [h for h in s.fabric.recall(QUERY, k=5, sources=["chats"]) if h.ref == tid]
    assert hits and hits[0].snippet.startswith("Customer furious"), [(h.ref, h.snippet) for h in hits]
    found = [h for h in MH.similar_history(s.engine, s.emb, QUERY) if h.ref == tid]
    assert found[0].seq == 48 and found[0].snippet.startswith("Customer furious")  # where it is NOW
    assert len(_vectors(s.engine)) == 200  # the reader dropped nothing
    asked = len(s.model.calls)
    got = MH.history_pass(s.p, pause=lambda: False)
    assert got == {"embedded": 2, "more": False, "moved": 200}, got
    assert len(s.model.calls) - asked == 2
    assert sorted(s.model.calls[asked:]) == sorted(lines[200:])
    _rows_match_their_text(s.engine)


def test_a_message_whose_text_is_nowhere_in_its_chat_is_still_dropped_by_the_reader(hist):
    """The other side of the move: a row whose text no current message of its
    chat has is gone, and the reader deletes it."""
    s = hist
    t = _seed(s)
    _drain(s.p)
    s.index.sync_thread(t["angry"], "chat", "Monday", "",
                        [{"role": "user", "content": "I am sorry to hear that."},
                         {"role": "assistant", "content": "Bake rye loaves with spelt flour tonight."}])
    assert t["angry"] not in _chat_refs(s.fabric.recall(QUERY, k=5, sources=["chats"]))
    assert MH.sig_of(ANGRY) not in {r.sig for r in _vectors(s.engine)}
    # The reply moved to position 0: the reader keeps its row for the pass.
    assert MH.sig_of("I am sorry to hear that.") in {r.sig for r in _vectors(s.engine)}


def _statements(engine, run) -> list[tuple[str, tuple]]:
    """Every statement *run* sends to the database, with its parameters."""
    from sqlalchemy import event

    seen: list[tuple[str, tuple]] = []

    def grab(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        seen.append((statement, tuple(parameters or ())))

    event.listen(engine, "before_cursor_execute", grab)
    try:
        run()
    finally:
        event.remove(engine, "before_cursor_execute", grab)
    return seen


#: What a probe for ONE position must read: that position, by ref AND seq.
ONE_POSITION = MH.PROBE_INDEX + " (ref=? AND seq=?"


def _probes_off_the_ref_index(plan: list[tuple]) -> list[str]:
    """The plan lines that look up history messages other than through the
    ``ref`` index: a SEARCH of ``searchdocrecord`` by another index, a
    SEARCH inside a correlated subquery (run once per outer row) that does
    not bind both ``ref`` and ``seq`` (it would read the whole chat), or a
    SCAN of it inside a subquery."""
    alias = re.compile(r"^(SEARCH|SCAN) (d|d2|d3|searchdocrecord)\b")
    detail = {int(r[0]): str(r[3]) for r in plan}
    parent = {int(r[0]): int(r[1]) for r in plan}

    def correlated(node: int) -> bool:
        up = parent.get(node, 0)
        while up:
            if "CORRELATED" in detail.get(up, ""):
                return True
            up = parent.get(up, 0)
        return False

    bad = []
    for node, line in detail.items():
        m = alias.match(line)
        if not m:
            continue
        if m.group(1) == "SEARCH" and "ix_searchdocrecord_ref" not in line:
            bad.append(line)
            continue
        if m.group(1) == "SEARCH" and correlated(node) and ONE_POSITION not in line:
            bad.append(line)
            continue
        up = parent.get(node, 0)
        while m.group(1) == "SCAN" and up:
            if "SUBQUERY" in detail.get(up, ""):
                bad.append(line)
                break
            up = parent.get(up, 0)
    return bad


def test_every_probe_of_the_history_goes_through_the_ref_index(hist):
    """With no statistics SQLite picks between the one-column ``kind`` and
    ``ref`` indexes of ``searchdocrecord`` by their order in the schema, which
    differs from one database to the next. Through ``kind`` every probe walks
    every message of that kind: a pass grows with the square of the history.
    Every statement the module runs on the history (the reader and its
    moved-message lookup, the move, the gone sweep, the to-do list) is
    EXPLAINed with the kind index created last, then the ref index."""
    import sqlite3

    s = hist
    lines = _long_chat(60)  # the angry message at 50
    tid = _thread(s, "Long", lines)
    gone = _thread(s, "Gone", [BREAD, "Sounds good to me."])
    assert _drain(s.p) == 62
    s.index.drop_thread(gone)
    _shift(s, tid, lines + ["Bake bread with flour this weekend.", "Happy to bake the bread."])
    got = _statements(s.engine, lambda: (
        MH.similar_history(s.engine, s.emb, QUERY),
        MH.sweep_gone(s.engine),
        MH.history_pass(s.p, pause=lambda: False),
    ))
    history = [(q, p) for q, p in got if "searchdocrecord" in q.lower()]
    # Each kind of lookup was really run (never a pass over nothing).
    for needle in ("EXISTS (SELECT 1 FROM meaningvector m2", "searchdocrecord d3", "ref = ? ORDER BY n",
                   "IN (SELECT m.n FROM meaningvector m WHERE m.kind IN", "searchdocrecord d2",
                   "ij_meaning_sig(d.text) IN"):
        assert any(needle in q for q, _p in history), needle
    path = str(s.engine.url.database)
    for last, cols in (("kind", "kind"), ("ref", "ref"), ("ref_seq", "ref, seq")):
        con = sqlite3.connect(path)
        try:
            con.create_function(MH.SIG_SQL, 1, MH.sig_of, deterministic=True)
            con.execute(f"DROP INDEX ix_searchdocrecord_{last}")
            con.execute(f"CREATE INDEX ix_searchdocrecord_{last} ON searchdocrecord ({cols})")
            con.commit()
            plans = {q: con.execute("EXPLAIN QUERY PLAN " + q, p).fetchall() for q, p in history}
        finally:
            con.close()
        bad = {q: _probes_off_the_ref_index(plan) for q, plan in plans.items()}
        bad = {q: lines for q, lines in bad.items() if lines}
        assert not bad, (last, bad)
        assert sum("ix_searchdocrecord_ref" in str(r[3]) for plan in plans.values() for r in plan) >= 5
        # The four per-row probes (_gone_sql, _moved_refs, _history_todo,
        # _moved_docs) each read one position.
        assert sum(ONE_POSITION in str(r[3]) for plan in plans.values() for r in plan) >= 4, plans


def test_with_no_vector_the_loops_sweep_reads_no_history(hist):
    """Search by meaning never turned on: the loop's sweep (every pass, also
    while off) and the move read one row of ``meaningvector`` and nothing of
    the history."""
    s = hist
    _seed(s)
    _thread(s, "Long", _long_chat(40))
    assert _vectors(s.engine) == []
    got = _statements(s.engine, lambda: (MH.sweep_gone(s.engine), MH.move_vectors(s.engine)))
    assert [q for q, _p in got if "searchdocrecord" in q.lower()] == []
    assert [q for q, _p in got if "meaningvector" in q.lower()] == ["SELECT 1 FROM meaningvector LIMIT 1"] * 2


# ---- review 4: one very long chat, and two rows of one text ----
def _vm_steps(engine, run) -> int:
    """SQLite's own work for every statement *run* sends, in thousands of
    virtual-machine steps (a measure of rows read that no clock can skew)."""
    from sqlalchemy import event

    ticks = [0]

    def tick() -> int:
        ticks[0] += 1
        return 0

    def grab(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        cursor.connection.set_progress_handler(tick, 1000)

    event.listen(engine, "before_cursor_execute", grab)
    try:
        run()
    finally:
        event.remove(engine, "before_cursor_execute", grab)
    return ticks[0]


def _long_settled_chat(s, n: int, text=lambda seq: f"Line {seq}: notes on the garden shed plan.",
                       ref: str = "chat_long_settled", models: tuple[str, ...] = (MODEL,)) -> str:
    """One chat of *n* messages (200 live, the rest older, as ``add_older``
    keeps them) where every message already has its vector: nothing moved,
    nothing gone. Written straight to the tables, as a long-used record holds
    them."""
    import sqlite3

    from iron_jarvis.core._numpy import np

    at = "2026-12-01 10:00:00.000000"
    blob = np.asarray([0.0] * 7 + [1.0], dtype=np.float32).tobytes()
    texts = [(seq, text(seq)) for seq in range(200 - n, 200)]
    con = sqlite3.connect(str(s.engine.url.database))
    try:
        con.executemany(
            "INSERT INTO searchdocrecord (id, kind, thread_id, ref, seq, role, text, project_id, at, title) "
            "VALUES (?, 'chat', ?, ?, ?, 'user', ?, '', ?, 'Long')",
            [(f"sdoc_{ref}_{seq}", ref, ref, seq, t, at) for seq, t in texts])
        con.executemany(
            "INSERT INTO meaningvector (kind, ref, seq, model, dim, v, sig, at) VALUES ('chat', ?, ?, ?, 8, ?, ?, ?)",
            [(ref, seq, model, blob, MH.sig_of(t), at) for seq, t in texts for model in models])
        con.commit()
    finally:
        con.close()
    return ref


def _drop_position_index(s) -> None:
    """The table as a record made before 16-c has it: no position index."""
    import sqlite3

    con = sqlite3.connect(str(s.engine.url.database))
    try:
        con.execute(f"DROP INDEX IF EXISTS {MH.PROBE_INDEX}")
        con.commit()
    finally:
        con.close()


def _has_position_index(s) -> bool:
    import sqlite3

    con = sqlite3.connect(str(s.engine.url.database))
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
                           (MH.PROBE_INDEX,)).fetchone() is not None
    finally:
        con.close()


LONG_CHAT = 3000
#: Thousands of SQLite steps a whole settled pass may take over the
#: 3,000-message chat: linear in the chat (one look-up of each position).
#: Measured: 0.28 per message with the position index (825 in all, at
#: 1,500 and 3,000 messages alike); through ``ref`` alone 23 per message at
#: 1,500 and 45 at 3,000 (135,714 in all), growing with the chat.
STEP_BUDGET = 5 * LONG_CHAT


def test_a_pass_over_one_very_long_settled_chat_stays_linear(hist):
    """A chat's older messages are never capped: one long-running chat holds
    thousands of positions under one ``ref``. A pass where nothing changed
    (the loop's sweep on every pass, the move, the to-do list, the pass's own
    sweep) reads each position once, never the whole chat for each one. The
    record is an older one (no position index): the first pass builds it."""
    s = hist
    _drop_position_index(s)
    _long_settled_chat(s, LONG_CHAT)
    assert len(_vectors(s.engine)) == LONG_CHAT
    asked = len(s.model.calls)
    out: dict = {}

    def one_pass() -> None:
        out["gone"] = MH.sweep_gone(s.engine)
        out["moved"] = MH.move_vectors(s.engine)
        out["todo"] = MH._history_todo(s.engine, MODEL, 200)
        out["pass"] = MH.history_pass(s.p, pause=lambda: False)

    steps = _vm_steps(s.engine, one_pass)
    assert out["gone"] == 0 and out["moved"] == (0, False) and out["todo"] == [], out
    assert out["pass"].get("embedded", 0) == 0, out
    assert len(s.model.calls) == asked  # nothing was asked of the model
    assert len(_vectors(s.engine)) == LONG_CHAT
    assert _has_position_index(s)  # the pass built it for the older table
    assert steps < STEP_BUDGET, steps


def test_a_new_record_has_the_position_index_and_a_record_with_no_vector_never_builds_it(hist):
    """A new record gets the position index from the model. An older record
    whose owner never turned search by meaning on (no vector) never has its
    history read to build it: the loop's sweep stops at the empty table."""
    s = hist
    assert _has_position_index(s)
    _drop_position_index(s)
    _seed(s)
    assert MH.sweep_gone(s.engine) == 0
    assert MH.move_vectors(s.engine) == (0, False)
    assert not _has_position_index(s)


def test_two_rows_of_one_text_in_a_shifted_chat_give_one_hit(hist):
    """The same text twice in a long chat, then one more exchange, and a
    search before the pass: both rows resolve to the same current message,
    which is answered once (a second copy would push another result out of
    the limit)."""
    s = hist
    lines = [ANGRY if i in (50, 100) else f"Line {i}: notes on the garden shed plan." for i in range(200)]
    tid = _thread(s, "Long", lines)
    _drain(s.p)
    assert sum(r.sig == MH.sig_of(ANGRY) for r in _vectors(s.engine)) == 2
    _shift(s, tid, lines + ["Bake bread with flour this weekend, please.", "Happy to bake the bread with you."])
    found = [h for h in MH.similar_history(s.engine, s.emb, QUERY) if h.ref == tid]
    angry = [h for h in found if h.snippet.startswith("Customer furious")]
    assert len(angry) == 1, [(h.seq, h.snippet) for h in found]
    assert angry[0].seq in (48, 98)  # where it is NOW
    seqs = [h.seq for h in found]
    assert len(seqs) == len(set(seqs)), seqs
    assert len(_vectors(s.engine)) == 200  # the reader dropped nothing


# ---- review 5: one text repeated thousands of times in one chat ----
REPEATED = "Notice: the nightly copy of the folder finished on time."


def test_a_pass_over_one_settled_chat_of_one_repeated_text_stays_linear(hist):
    """A phone or automation thread keeps every older message under one
    ``ref``, and the same notice can come thousands of times. Nothing moved,
    so the move must tell that from each message's own position, never by
    pairing every copy of the text with every other copy (the square of the
    copies). A second model's row in another chat must not make the move walk
    this chat's copies of the first model either."""
    s = hist
    _long_settled_chat(s, LONG_CHAT, text=lambda seq: REPEATED if seq % 10 else f"Line {seq}: the garden shed plan.")
    _long_settled_chat(s, 1, text=lambda seq: REPEATED, ref="chat_two_models",
                       models=(MODEL, "other-model:latest"))
    assert sum(r.sig == MH.sig_of(REPEATED) for r in _vectors(s.engine)) == LONG_CHAT * 9 // 10 + 2
    # A settled chat is never one that needs a move: copies of one text are
    # each at a position that already holds a row of it (else every pass
    # would read such chats again, and with more than MOVE_REFS of them the
    # pass would wait for moves forever).
    with session_scope(s.engine) as db:
        MH._with_sig(db)
        kinds, params = MH._kind_clause(MH.HISTORY_KINDS)
        assert MH._moved_refs(db, kinds, params, 10) == []
    asked = len(s.model.calls)
    out: dict = {}

    def one_pass() -> None:
        out["gone"] = MH.sweep_gone(s.engine)
        out["moved"] = MH.move_vectors(s.engine)
        out["todo"] = MH._history_todo(s.engine, MODEL, 200)
        out["pass"] = MH.history_pass(s.p, pause=lambda: False)

    steps = _vm_steps(s.engine, one_pass)
    assert out["gone"] == 0 and out["moved"] == (0, False) and out["todo"] == [], out
    assert out["pass"].get("embedded", 0) == 0, out
    assert len(s.model.calls) == asked  # nothing was asked of the model
    assert len(_vectors(s.engine)) == LONG_CHAT + 1  # the pass drops only the other model's row
    assert steps < STEP_BUDGET, steps


# --------------------------------------------------------------------------- #
# H-21 (fix release for 16-c): a deleted long chat goes within the hour, and
# every door that asks by meaning names a search model that did not answer
# --------------------------------------------------------------------------- #
class Down(Meaningful):
    """The search model is down: every call fails as a refused connection."""

    def embed(self, text: str) -> list[float]:
        from iron_jarvis.memory.embeddings import EmbedderError

        self.calls.append(text)
        raise EmbedderError("connection refused")


class _Stop(Exception):
    """Ends a driven meaning loop (raised from its injected nap)."""


async def _drive_loop(d, p, *, until_s: float, replying=None) -> list[tuple[float, int]]:
    """The REAL meaning loop on an injected clock: ``(seconds, vectors left)``
    after every pass, until the clock passes ``until_s``."""
    clock = [0.0]
    seen: list[tuple[float, int]] = []

    async def nap(s: float) -> None:
        clock[0] += float(s)
        if clock[0] > until_s:
            raise _Stop()

    def tick(ok: bool, exc) -> None:
        assert ok, exc
        seen.append((clock[0], len(_vectors(p.engine))))

    with pytest.raises(_Stop):
        await M.meaning_loop(d, tick, sleep=nap)
    return seen


@pytest.mark.parametrize("state", ["off", "on"])
async def test_a_deleted_long_chat_leaves_no_vector_within_the_hour(tmp_path, monkeypatch, state):
    # H-21 item 5a: the sweep drops at most SWEEP_MAX rows a kind a pass. A
    # deleted 1,200-message chat used to keep 700 vectors (200 while on) for
    # a whole idle wait (an hour) after the look that saw it. Now a look that
    # stops at its cap with rows left asks for the next one soon
    # (LOOP_PACE_S), whatever the state: no vector of it is left within the
    # hour of that look, nor a minute after it. The REAL loop, on an injected
    # clock (no sleep).
    from iron_jarvis.daemon.app import create_app

    MH._MATRICES.clear()
    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    ref = _long_settled_chat(SimpleNamespace(engine=p.engine), 1200, ref="t-big")
    kept = _thread(SimpleNamespace(engine=p.engine, index=d.search_index), "Weekend", [BREAD, "Sounds good."])
    if state == "on":
        M.switch_of(p).switch(Meaningful())
        assert MH.history_pass(p, pause=lambda: False)["embedded"] == 2
        monkeypatch.setattr(M, "reread_pass", lambda _p: {"more": False})
        assert M.state(p) == M.ON
    else:
        M.switch_of(p).switch(MockEmbedder())
        assert M.state(p) == M.OFF
    monkeypatch.setattr(M, "look_is_due", lambda *_a: False)
    monkeypatch.setattr(M, "negligible_on", lambda *_a, **_k: None)
    monkeypatch.setattr(M, "replying", lambda: False)
    before = len(_vectors(p.engine))
    assert before == 1200 + (2 if state == "on" else 0)
    d.search_index.drop_thread(ref)
    seen = await _drive_loop(d, p, until_s=M.LOOP_FIRST_S + M.LOOP_IDLE_S)
    first_at, first_left = seen[0]
    assert first_at == M.LOOP_FIRST_S and before - 1200 < first_left < before  # the look that saw it
    within = [left for at, left in seen if at < first_at + M.LOOP_IDLE_S]
    assert within[-1] == before - 1200, seen  # nothing of it left within the hour
    gone_at = min(at for at, left in seen if left == before - 1200)
    assert gone_at <= first_at + 2 * M.LOOP_PACE_S, seen
    assert ref not in {r.ref for r in _vectors(p.engine)}
    # Nothing else was dropped.
    assert {r.ref for r in _vectors(p.engine)} == ({kept} if state == "on" else set())


async def test_the_next_look_soon_still_waits_while_a_reply_is_written(tmp_path, monkeypatch):
    # H-21 item 5a: the sooner look is still paused while a chat reply is
    # written (it waits LOOP_PACE_S and asks again), and nothing of the
    # sweep runs meanwhile.
    from iron_jarvis.daemon.app import create_app

    MH._MATRICES.clear()
    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    ref = _long_settled_chat(SimpleNamespace(engine=p.engine), 1200, ref="t-big")
    M.switch_of(p).switch(MockEmbedder())
    monkeypatch.setattr(M, "look_is_due", lambda *_a: False)
    monkeypatch.setattr(M, "negligible_on", lambda *_a, **_k: None)
    d.search_index.drop_thread(ref)
    # Replying at the first look, free at the second, replying at the third
    # (one sweep between), then free.
    answers = iter([True, False, True, True])
    monkeypatch.setattr(M, "replying", lambda: next(answers, False))
    seen = await _drive_loop(d, p, until_s=M.LOOP_FIRST_S + 4 * M.LOOP_PACE_S + 1)
    t0 = M.LOOP_FIRST_S
    assert seen[:2] == [(t0 + M.LOOP_PACE_S, 700), (t0 + 4 * M.LOOP_PACE_S, 200)], seen


async def test_with_search_by_meaning_never_on_the_loop_keeps_its_idle_wait(tmp_path, monkeypatch):
    # H-21 item 5a: no vector at all (search by meaning never turned on):
    # nothing to sweep, so no sooner look; the loop waits its idle hour.
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    d.search_index.sync_thread("t1", "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    d.search_index.drop_thread("t1")
    M.switch_of(p).switch(MockEmbedder())
    monkeypatch.setattr(M, "look_is_due", lambda *_a: False)
    monkeypatch.setattr(M, "negligible_on", lambda *_a, **_k: None)
    monkeypatch.setattr(M, "replying", lambda: False)
    assert MH.sweep_pass(p.engine) == (0, False)
    seen = await _drive_loop(d, p, until_s=M.LOOP_FIRST_S + M.LOOP_IDLE_S + 1)
    assert [at for at, _n in seen] == [M.LOOP_FIRST_S, M.LOOP_FIRST_S + M.LOOP_IDLE_S]


# ---- H-21 item 5b: the search model is down at query time ----------------
def _down_said(model) -> str:
    return MH.DOWN_WORDS.format(name=MH.model_words(model))


def test_the_down_sentence_names_the_model_and_says_words_only():
    said = _down_said(Down())
    assert MODEL in said and "on this PC" in said and "words only" in said and "did not answer" in said


async def test_door_1_recall_names_the_model_that_did_not_answer(hist):
    # Door 1 (memory/fabric.py: recall -> _sessions/_chats -> _by_meaning;
    # the recall tool): the hits are the words' own (never a made-up hit),
    # and the model is named.
    from iron_jarvis.memory.recall import RecallTool

    s = hist
    _seed(s)
    _drain(s.p)
    words_only = s.fabric.recall(QUERY, k=5, sources=["chats", "sessions"], meaning=False)
    down = Down()
    s.sw.switch(down)
    MH._QUERIES.clear()
    notes: list[str] = []
    got = s.fabric.recall(QUERY, k=5, sources=["chats", "sessions"], meaning_down=notes)
    assert _as_rows(got) == _as_rows(words_only)
    assert notes == [MH.model_words(down)]
    MH._QUERIES.clear()
    tool = await RecallTool(s.fabric).execute({"query": QUERY, "sources": ["chats"]},
                                              SimpleNamespace(session_id="chat", thread_id=""))
    assert tool.ok and tool.data["meaning_down"] == _down_said(down)
    assert tool.output.endswith(_down_said(down))
    # The control: the model answers, nothing is said.
    s.sw.switch(Meaningful())
    MH._QUERIES.clear()
    fine = await RecallTool(s.fabric).execute({"query": QUERY, "sources": ["chats"]},
                                              SimpleNamespace(session_id="chat", thread_id=""))
    assert "meaning_down" not in fine.data and "did not answer" not in fine.output


async def test_door_2_the_history_tool_names_the_model_and_never_says_no_match_alone(hist):
    # Door 2 (search/tools.py: history_search): "No past conversation
    # matched" is true for words only; the model that did not answer is
    # named beside it.
    s = hist
    _seed(s)
    _drain(s.p)
    down = Down()
    s.sw.switch(down)
    MH._QUERIES.clear()
    tool = HistorySearchTool(s.index, s.emb)
    got = await tool.execute({"query": QUERY}, SimpleNamespace(session_id="chat", thread_id=""))
    assert got.ok and got.data["hits"] == []
    assert got.output == ("No past conversation matched that search (nothing indexed matches those "
                          "words/filters). " + _down_said(down))
    assert got.data["meaning_down"] == _down_said(down)
    # Found by words: the hits are the words' own, the sentence under them.
    MH._QUERIES.clear()
    by_words = await tool.execute({"query": "bread"}, SimpleNamespace(session_id="chat", thread_id=""))
    assert by_words.data["hits"] and by_words.output.endswith(_down_said(down))
    # The control: the model answers, nothing is said.
    s.sw.switch(Meaningful())
    MH._QUERIES.clear()
    fine = await tool.execute({"query": QUERY}, SimpleNamespace(session_id="chat", thread_id=""))
    assert fine.data["hits"] and "meaning_down" not in fine.data and "did not answer" not in fine.output


def test_doors_3_and_4_ctrl_k_and_search_all_name_the_model(tmp_path):
    # Door 3 (daemon/routes/search.py: /search/history) and door 4
    # (search/unified.py: find_history, /search/all's conversation lane).
    from iron_jarvis.daemon.app import create_app

    MH._MATRICES.clear()
    MH._QUERIES.clear()
    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    client = TestClient(app)
    d.search_index.sync_thread("thread-angry", "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    M.switch_of(p).switch(Meaningful())
    assert MH.history_pass(p, pause=lambda: False)["embedded"] == 1
    fine = client.get("/search/history", params={"q": QUERY}).json()
    assert fine["hits"] and "meaning_down" not in fine
    down = Down()
    M.switch_of(p).switch(down)
    MH._QUERIES.clear()
    got = client.get("/search/history", params={"q": QUERY}).json()
    assert got["hits"] == [] and got["meaning_down"] == _down_said(down)
    MH._QUERIES.clear()
    lane = client.get("/search/all", params={"q": QUERY}).json()
    assert lane["history"] == [] and lane["meaning_down"] == _down_said(down)


def test_door_1_the_memory_pages_recall_names_the_model(tmp_path):
    # Door 1 on the owner's own screen (daemon/routes/learning.py:
    # /memory/recall, the Memory page's Recall).
    from iron_jarvis.daemon.app import create_app

    MH._MATRICES.clear()
    MH._QUERIES.clear()
    app = create_app(str(tmp_path / "home"))
    d, p = app.state.d, app.state.platform
    client = TestClient(app)
    d.search_index.sync_thread("thread-angry", "chat", "Monday", "", [{"role": "user", "content": ANGRY}])
    M.switch_of(p).switch(Meaningful())
    MH.history_pass(p, pause=lambda: False)
    fine = client.get("/memory/recall", params={"q": QUERY, "sources": "chats"}).json()
    assert "meaning_down" not in fine
    down = Down()
    M.switch_of(p).switch(down)
    MH._QUERIES.clear()
    got = client.get("/memory/recall", params={"q": QUERY, "sources": "chats"}).json()
    assert got["meaning_down"] == _down_said(down)


async def test_door_5_ask_the_record_names_the_model_that_did_not_answer(record):
    # Door 5 (workmap/lookup.py: _meaning_matches -> work_matches; the
    # work_history tool's answer).
    s = record
    _work_chat(s, "Reply to the furious courier complaint", PLAIN, hours_ago=3)
    _work_chat(s, "Weekend bread recipe", PLAIN, hours_ago=1)
    s.wm.refresh(force=True)
    _drain(s.p)
    down = Down()
    s.sw.switch(down)
    MH._QUERIES.clear()
    got = await _ask(s, args={"query": "upset shipping"})
    assert _titles(got) == []  # by words alone, as before: never a made-up hit
    assert got.data["meaning_down"] == _down_said(down) and got.output.endswith(_down_said(down))
    MH._QUERIES.clear()
    found = await _ask(s, args={"query": "bread recipe"})
    assert _titles(found) == ["Weekend bread recipe"] and _down_said(down) in found.output
    # The control: the model answers.
    s.sw.switch(Meaningful())
    MH._QUERIES.clear()
    fine = await _ask(s, args={"query": "upset shipping"})
    assert _titles(fine) == ["Reply to the furious courier complaint"]
    assert "meaning_down" not in fine.data and "did not answer" not in fine.output


class _FakeModelFile:
    """Stands in for the loaded model file of the search model that comes
    with Iron Jarvis (no file is read): it embeds as :class:`Meaningful`."""

    def embed(self, text: str) -> list[float]:
        return Meaningful().embed(text)


async def test_the_search_model_that_comes_with_iron_jarvis_is_named_in_its_own_words(hist):
    # Review 2 of H-21: the model D-16.1 turns on by default does not load
    # (or cannot read the text) at query time. Its engine name is never shown
    # (VOCABULARY.md): every door names it as "the search model that comes
    # with Iron Jarvis", as the held path (``choice_words``) already does.
    from iron_jarvis import meaning_model as mm
    from iron_jarvis.memory.builtin_embedder import WORDS, BuiltinEmbedder
    from iron_jarvis.memory.recall import RecallTool

    s = hist
    _seed(s)
    folder = s.tmp / "no-model-file-here"
    s.sw.switch(BuiltinEmbedder(folder, watch=False, loader=lambda p: _FakeModelFile()))
    assert _drain(s.p) > 0

    def broken(p):
        raise mm.ModelError("the model file could not be read")

    s.sw.switch(BuiltinEmbedder(folder, watch=False, loader=broken))
    MH._QUERIES.clear()
    MH._BASELINES.clear()
    notes: list[str] = []
    s.fabric.recall(QUERY, k=5, sources=["chats"], meaning_down=notes)
    assert notes == [WORDS], notes
    said_ok = MH.DOWN_WORDS.format(name=WORDS)
    MH._QUERIES.clear()
    recall = await RecallTool(s.fabric).execute({"query": QUERY, "sources": ["chats"]},
                                                SimpleNamespace(session_id="chat", thread_id=""))
    MH._QUERIES.clear()
    history = await HistorySearchTool(s.index, s.emb).execute({"query": QUERY},
                                                              SimpleNamespace(session_id="chat", thread_id=""))
    for got in (recall, history):
        said = got.data["meaning_down"]
        assert said == said_ok, said
        assert mm.MODEL_NAME not in said and "minilm" not in said.lower() and "onnx" not in said.lower(), said
        assert said in got.output


async def test_a_chosen_model_held_since_it_did_not_answer_is_named_too(hist):
    # The chosen model did not answer at start (held: the stand-in serves for
    # it, ``meaning.HELD_NO_ANSWER``): every door names IT, by its choice.
    s = hist
    _seed(s)
    _drain(s.p)
    choice = M.choice_id(M.KIND_OLLAMA, MODEL, WHERE)
    s.sw.switch(MockEmbedder(), held=choice, held_why=M.HELD_NO_ANSWER)
    MH._QUERIES.clear()
    name = M.choice_words(choice)
    assert name and MODEL in name
    notes: list[str] = []
    s.fabric.recall(QUERY, k=5, sources=["chats"], meaning_down=notes)
    assert notes == [name]
    tool = await HistorySearchTool(s.index, s.emb).execute({"query": QUERY},
                                                           SimpleNamespace(session_id="chat", thread_id=""))
    assert tool.data["meaning_down"] == MH.DOWN_WORDS.format(name=name)
    # Held while it waits for its first try (not a model that failed): not said.
    s.sw.switch(MockEmbedder(), held=choice, held_why=M.HELD_WAITING)
    notes = []
    s.fabric.recall(QUERY, k=5, sources=["chats"], meaning_down=notes)
    assert notes == []
