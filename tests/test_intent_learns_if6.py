"""Intent-first release 6: IT LEARNS FROM WHAT IT MISSED.

(``docs/INTENT-FIRST-TOOLS-PLAN-2026-12-03.md``, section 6, and the owner's
choice 6 of 2026-12-04: keep "asked like this, that tool did the job" on this
PC, shown in Improvements, the user's to clear.)

Pinned here, through the real lanes and routes (only the model is scripted):

1. a request that went wrong, from any of its three places (the reply said it
   could not though Iron Jarvis has it, a pick of the understanding step got
   no place, the bug icon), joins ONE group per kind of miss: three misses of
   one kind are ONE suggestion in Improvements with a count of 3, in the
   user's own words, with what would fix it; one alone waits (paced like
   20-a's misses) and the list is capped at the inbox's own bound;
2. a reply whose tool calls all ran keeps ONE example, in each lane; a later
   similar request shows it to the understanding step (a stand-in step
   records what it was shown); a reply whose call failed keeps nothing;
3. a Local only chat keeps nothing, in each lane, and a pressed bug icon in a
   Local only chat keeps nothing;
4. forgetting an example (its own route, the page's and chat's press) takes
   it out of what the step is shown; Forget all takes every one;
5. the caps hold: examples kept, examples shown, groups listed;

and around them: the examples wait for nothing (never in the inbox's total),
a step whose model leaves this network is never shown words that stayed on
it, chat is told an example's words only in a turn that stays on this
network, and "forget how I asked for X" brings the list and its answer.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text as sql

from iron_jarvis.capability_search import learned as L
from iron_jarvis.capability_search import route as RT
from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from tests.test_chat_approvals_v1187 import _asgi_post
from tests.test_script_power_lanes_v1473 import Model, _body, _call, _post, _stream

C = importlib.import_module("iron_jarvis.inbox.collect")
IT = importlib.import_module("iron_jarvis.inbox.tools")

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

RENAME = "rename these files: f0.txt becomes first.txt"
RENAME_LATER = "rename these files: f1.txt becomes second.txt"
MERGE_ASKS = (
    "combine the two invoices into one PDF please",
    "put these statements together into a single PDF",
    "merge the scanned pages into one document",
)
LANES = pytest.mark.parametrize("lane", ["stream", "post"])


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    for i in range(6):
        (ws / f"f{i}.txt").write_text(f"file {i}\n", encoding="utf-8")
    yield app, ws
    p = app.state.platform
    if p.repl is not None:
        asyncio.run(p.repl.dispose_all())


def _rows(app, table: str, cols: str) -> list[tuple]:
    """Read with plain SQL (no import of the module that keeps them)."""
    with session_scope(app.state.platform.engine) as db:
        try:
            return [tuple(r) for r in db.exec(sql(f"SELECT {cols} FROM {table} ORDER BY rowid")).all()]
        except Exception as exc:  # noqa: BLE001 — no table yet: nothing kept
            if "no such table" in str(exc):
                return []
            raise


def _examples(app) -> list[tuple]:
    return _rows(app, "askedexample", "words, tools_json, provider, stays_here")


async def _lane(app, ws, lane: str, ask: str, model: Model, **extra):
    body = _body(ws, ask, **extra)
    if lane == "stream":
        return await _stream(app, body, model)
    return await _post(app, body, model)


async def _inbox(app) -> dict:
    from iron_jarvis.daemon.routes.improvements import answer_through_route  # noqa: F401 — the app's router

    status, raw = await _asgi_get(app, "/improvements")
    assert status == 200, raw
    return json.loads(raw)


async def _asgi_get(app, path: str) -> tuple[int, bytes]:
    from tests.test_chat_approvals_v1187 import _scope

    scope = _scope(path, b"")
    scope["method"] = "GET"
    sent = {"done": False}

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    status, chunks = 0, []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app(scope, receive, send)
    return status, b"".join(chunks)


class _Step:
    """A stand-in understanding step: records the message it was shown and
    answers a fixed list."""

    def __init__(self, answer: str = "[]") -> None:
        self.shown: list[str] = []
        self.answer = answer

    async def complete(self, *, provider=None, model=None, system="", messages=None, tools=None, **kw):
        self.shown.append(str(getattr((messages or [None])[-1], "content", "")))
        return RouteResult(LLMResponse(text=self.answer), provider or "custom", model or "m")


def _rename_id(app) -> str:
    _text, by_id = RT.catalog(app.state.platform)
    ids = [i for i, e in by_id.items() if getattr(e, "kind", "") == "tool" and (e.tool or i) == "rename_file"]
    assert ids, "rename_file is on the step's list"
    return ids[0]


async def _ask_step(app, words: str, provider: str = "mock") -> str:
    step = _Step()
    real = app.state.platform.router.complete
    app.state.platform.router.complete = step.complete
    try:
        body = SimpleNamespace(messages=[{"role": "user", "content": words}], attachments=[], thread_files=[],
                               workspace_dir="")
        await RT.route_request(SimpleNamespace(platform=app.state.platform), body, provider, "m")
    finally:
        app.state.platform.router.complete = real
    assert step.shown, "the step was asked"
    return step.shown[-1]


def _reply_seam(app, ws, words: str, *, record: dict | None = None, ran=(), failed=(), refused=(),
                trust: dict | None = None, turn: str = "t1", local_only: bool = False):
    """The lanes' own seam (``chat_turn.learn_from_reply``) with a reply's
    record and ledger as the lane holds them."""
    body = SimpleNamespace(messages=[{"role": "user", "content": words}], thread_id="chat_x", turn_id=turn,
                           local_only=local_only)
    understood = SimpleNamespace(record=lambda: record or {"v": 1, "state": "off", "why": "setting"})
    return CT.learn_from_reply(SimpleNamespace(platform=app.state.platform), body, None, understood=understood,
                               tools_used=list(ran), failed=list(failed), refused=list(refused),
                               trust_state=trust or {}, provider="mock", model="mock")


def _no_place(feature: str, why: str = "budget") -> dict:
    return {"v": 1, "state": "answered", "used": "first",
            "picks": [{"id": feature, "kind": "tool", "got": "none", "why": why}]}


# =========================================================================== #
# 1. three misses of one kind are ONE suggestion with a count of 3
# =========================================================================== #
@pytest.mark.asyncio
async def test_three_misses_of_one_kind_are_one_suggestion_with_a_count_of_three(desk):
    app, ws = desk
    for n, ask in enumerate(MERGE_ASKS):
        await _reply_seam(app, ws, ask, record=_no_place("pdf_arrange"), turn=f"t{n}")
    inbox = await _inbox(app)
    wrong = [i for i in inbox["items"] if i["kind"] == C.KIND_WENT_WRONG]
    assert len(wrong) == 1, wrong
    item = wrong[0]
    assert item["extra"]["count"] == 3
    assert item["title"].startswith("Went wrong 3 times: ")
    assert [e.split(": ", 1)[1] for e in item["evidence"]] == [f"“{a}”" for a in MERGE_ASKS], "the user's words"
    assert "What would fix it" in item["why"]
    assert item["accept"]["path"].endswith("/note") and item["decline"]["path"].endswith("/decline")
    group = [g for g in inbox["groups"] if g["kind"] == C.KIND_WENT_WRONG][0]
    assert group["count"] == 1 and not group.get("quiet")


@pytest.mark.asyncio
async def test_a_different_reason_or_feature_is_another_kind_and_a_user_choice_is_no_miss(desk):
    app, ws = desk
    await _reply_seam(app, ws, MERGE_ASKS[0], record=_no_place("pdf_arrange", "budget"), turn="a")
    await _reply_seam(app, ws, MERGE_ASKS[1], record=_no_place("pdf_arrange", "cannot_ask"), turn="b")
    await _reply_seam(app, ws, MERGE_ASKS[2], record=_no_place("rename_file", "budget"), turn="c")
    # Never a miss: the user's own Never run, a tool already there, a
    # question that asked for nothing.
    for n, why in enumerate(("denied", "already", "not_asked", "local", "low_trust")):
        await _reply_seam(app, ws, MERGE_ASKS[0], record=_no_place("pdf_arrange", why), turn=f"u{n}")
    groups = _rows(app, "wentwronggroup", "key, count")
    assert sorted(groups) == sorted([("no_place|pdf_arrange|budget", 1), ("no_place|pdf_arrange|cannot_ask", 1),
                                     ("no_place|rename_file|budget", 1)])


@pytest.mark.asyncio
async def test_one_miss_alone_waits_and_a_declined_kind_is_not_listed_again(desk):
    app, ws = desk
    await _reply_seam(app, ws, MERGE_ASKS[0], record=_no_place("pdf_arrange"), turn="a")
    assert not [i for i in (await _inbox(app))["items"] if i["kind"] == C.KIND_WENT_WRONG], "paced like 20-a"
    await _reply_seam(app, ws, MERGE_ASKS[1], record=_no_place("pdf_arrange"), turn="b")
    item = [i for i in (await _inbox(app))["items"] if i["kind"] == C.KIND_WENT_WRONG][0]
    status, raw = await _asgi_post(app, item["decline"]["path"], {})
    assert status == 200, raw
    await _reply_seam(app, ws, MERGE_ASKS[2], record=_no_place("pdf_arrange"), turn="c")
    assert not [i for i in (await _inbox(app))["items"] if i["kind"] == C.KIND_WENT_WRONG]
    assert _rows(app, "wentwronggroup", "count, status") == [(3, "declined")], "joined quietly"


@pytest.mark.asyncio
async def test_the_same_reply_is_one_miss(desk):
    app, ws = desk
    for _ in range(3):
        await _reply_seam(app, ws, MERGE_ASKS[0], record=_no_place("pdf_arrange"), turn="same")
    assert _rows(app, "wentwronggroup", "count") == [(1,)]


@pytest.mark.asyncio
async def test_a_reply_that_said_it_could_not_is_a_miss_only_when_nothing_brought_then_ran(desk):
    app, ws = desk
    cant = {"v": 1, "state": "off", "why": "setting",
            "cant": {"state": "added", "lang": "en", "picks": [{"id": "pdf_arrange", "kind": "tool", "got": "asks"}]}}
    await _reply_seam(app, ws, MERGE_ASKS[0], record=cant, turn="a")
    await _reply_seam(app, ws, MERGE_ASKS[1], record=cant, ran=["pdf_arrange"], turn="b")
    page = {"v": 1, "state": "off", "why": "setting", "cant": {"state": "page", "lang": "en", "page": "page:x"}}
    await _reply_seam(app, ws, MERGE_ASKS[2], record=page, turn="c")
    nothing = {"v": 1, "state": "off", "why": "setting", "cant": {"state": "nothing", "lang": "en"}}
    await _reply_seam(app, ws, MERGE_ASKS[2], record=nothing, turn="d")
    assert sorted(_rows(app, "wentwronggroup", "key, count")) == [("cant|page:x|page", 1),
                                                                  ("cant|pdf_arrange|added", 1)]


@pytest.mark.asyncio
async def test_a_low_trust_turn_keeps_nothing(desk):
    app, ws = desk
    await _reply_seam(app, ws, MERGE_ASKS[0], record=_no_place("pdf_arrange"), ran=["rename_file"],
                      trust={"low": True})
    assert not _rows(app, "wentwrong", "id") and not _examples(app)


def test_the_bug_icon_under_a_reply_is_a_miss_once_and_never_in_a_local_only_chat(tmp_path):
    from tests.test_reply_fix_request_v1656 import QUESTION, THREAD, _chat, _client, _get, _seed_merge_case
    from iron_jarvis.core.models import ChatThreadRecord

    client, engine = _client(tmp_path)
    _seed_merge_case(engine)
    for _ in range(2):
        assert _get(client).status_code == 200
    with session_scope(engine) as db:
        rows = [tuple(r) for r in db.exec(sql("SELECT source, feature, words FROM wentwrong")).all()]
    assert rows == [("report", "read_file", QUESTION)], "the failed call names the kind; one press per reply"

    client2, engine2 = _client(tmp_path / "two")
    _seed_merge_case(engine2)
    with session_scope(engine2) as db:
        row = db.get(ChatThreadRecord, THREAD)
        row.setup_json = json.dumps({"local_only": True})
        db.add(row)
        db.commit()
    assert _get(client2).status_code == 200
    with session_scope(engine2) as db:
        try:
            got = db.exec(sql("SELECT COUNT(*) FROM wentwrong")).one()[0]
        except Exception as exc:  # noqa: BLE001
            assert "no such table" in str(exc)
            got = 0
    assert got == 0, "a Local only chat keeps nothing"
    assert _chat  # (imported for its shape)


def test_what_would_fix_it_is_said_for_each_kind_in_plain_words():
    for source, why in (("no_place", "budget"), ("no_place", "cannot_ask"), ("no_place", "other"),
                        ("cant", "added"), ("cant", "page"), ("report", "report")):
        words = L.fix_words(source, why)
        assert "What would fix it:" in words
        for engine_word in ("tool", "join", "pick", "budget", "lookup"):
            assert engine_word not in words.lower(), (source, why, words)


# =========================================================================== #
# 2. what worked is kept, and shown to the step
# =========================================================================== #
@LANES
@pytest.mark.asyncio
async def test_a_reply_whose_tool_did_the_job_keeps_one_example_and_a_later_request_shows_it(desk, lane):
    app, ws = desk
    model = Model([_call(1, "rename_file", path="f0.txt", new_path="first.txt"), "Done."])
    await _lane(app, ws, lane, RENAME, model)
    assert (ws / "first.txt").is_file(), "the call really ran"
    rows = _examples(app)
    assert [(w, json.loads(t)) for w, t, _p, _s in rows] == [(RENAME, ["rename_file"])]
    shown = await _ask_step(app, RENAME_LATER)
    assert RT.EXAMPLES_LEAD in shown
    assert f"{json.dumps(RENAME)} -> {_rename_id(app)}" in shown
    assert shown.rstrip().endswith(f"<message>\n{RENAME_LATER}\n</message>"), "the newest message is last"


@LANES
@pytest.mark.asyncio
async def test_a_reply_whose_tool_failed_keeps_nothing(desk, lane):
    app, ws = desk
    model = Model([_call(1, "rename_file", path="missing.txt", new_path="first.txt"), "Done."])
    await _lane(app, ws, lane, RENAME, model)
    assert not _examples(app)
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER)


@pytest.mark.asyncio
async def test_one_failed_or_refused_call_beside_one_that_ran_keeps_nothing(desk):
    app, ws = desk
    await _reply_seam(app, ws, RENAME, ran=["rename_file"], failed=["read_file"], turn="a")
    await _reply_seam(app, ws, RENAME, ran=["rename_file"], refused=[("shell", "permission denied")], turn="b")
    await _reply_seam(app, ws, RENAME, ran=["find_capability"], turn="c")
    assert not _examples(app)
    await _reply_seam(app, ws, RENAME, ran=["find_capability", "rename_file", "rename_file"], turn="d")
    assert [json.loads(t) for _w, t, _p, _s in _examples(app)] == [["rename_file"]], "the lookup is never the job"


@pytest.mark.asyncio
async def test_only_the_users_own_words_are_kept_never_an_attached_files_line(desk):
    app, ws = desk
    words = RENAME + "\n(Attached file at C:\\work\\secret-plan.txt)"
    await _reply_seam(app, ws, words, ran=["rename_file"])
    assert [w for w, *_ in _examples(app)] == [RENAME]
    blocks = SimpleNamespace(messages=[{"role": "user", "content": [{"type": "text", "text": RENAME}]}],
                             thread_id="x", turn_id="y", local_only=False)
    await CT.learn_from_reply(SimpleNamespace(platform=app.state.platform), blocks, None, understood=None,
                              tools_used=["rename_file"], trust_state={}, provider="mock", model="mock")
    assert len(_examples(app)) == 1, "a message that is not plain words of the user's own keeps nothing"


@pytest.mark.asyncio
async def test_a_step_whose_model_leaves_this_network_never_sees_words_that_stayed_here(desk, monkeypatch):
    app, ws = desk
    eng = app.state.platform.engine
    L.keep_example(eng, words=RENAME, tools=["rename_file"], folder="", provider="custom", stays_here=True)
    L.keep_example(eng, words="rename these files: a.txt becomes b.txt", tools=["rename_file"], folder="",
                   provider="openai", stays_here=False)
    import iron_jarvis.capability_search.task_step as TS

    monkeypatch.setattr(TS, "leaves_network", lambda *a, **k: True)
    shown = await _ask_step(app, RENAME_LATER, provider="anthropic")
    assert RT.EXAMPLES_LEAD not in shown, "neither went to this provider"
    shown = await _ask_step(app, RENAME_LATER, provider="openai")
    assert "a.txt becomes b.txt" in shown and RENAME not in shown
    monkeypatch.setattr(TS, "leaves_network", lambda *a, **k: False)
    shown = await _ask_step(app, RENAME_LATER, provider="custom")
    # Review 1: only examples kept from the provider the call is held to.
    assert RENAME in shown and "a.txt becomes b.txt" not in shown


# =========================================================================== #
# 3. a Local only chat keeps nothing
# =========================================================================== #
@LANES
@pytest.mark.asyncio
async def test_a_local_only_chat_keeps_nothing(desk, lane):
    app, ws = desk
    model = Model([_call(1, "rename_file", path="f0.txt", new_path="first.txt"), "Done."])
    await _lane(app, ws, lane, RENAME, model, local_only=True)
    assert (ws / "first.txt").is_file(), "the call ran"
    assert not _examples(app)
    assert not _rows(app, "wentwrong", "id")


@pytest.mark.asyncio
async def test_the_seam_keeps_nothing_under_the_local_only_scope(desk):
    from iron_jarvis.providers.egress import local_only_scope

    app, ws = desk
    with local_only_scope(True):
        await _reply_seam(app, ws, MERGE_ASKS[0], record=_no_place("pdf_arrange"), ran=["rename_file"])
    assert not _examples(app) and not _rows(app, "wentwrong", "id")


# =========================================================================== #
# 4. forgetting takes it out of what the step is shown
# =========================================================================== #
@pytest.mark.asyncio
async def test_forgetting_an_example_takes_it_out_of_what_the_step_is_shown(desk):
    app, ws = desk
    await _reply_seam(app, ws, RENAME, ran=["rename_file"])
    assert RENAME in await _ask_step(app, RENAME_LATER)
    inbox = await _inbox(app)
    asked = [i for i in inbox["items"] if i["kind"] == C.KIND_ASKED and not i["extra"].get("all")]
    assert len(asked) == 1 and asked[0]["title"].startswith(f"“{RENAME}”")
    assert "Undo is in Activity" in asked[0]["decline"]["note"]
    status, raw = await _asgi_post(app, asked[0]["decline"]["path"], {})
    assert status == 200, raw
    got = json.loads(raw)
    assert "Undo is in Activity" in got["note"] and "can't be undone" not in got["note"]
    assert not _examples(app)
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER)
    status, _raw = await _asgi_post(app, asked[0]["decline"]["path"], {})
    assert status == 404
    # Review 1: Activity's Undo puts it back, and the step is shown it again.
    status, raw = await _asgi_get(app, "/changes/day")
    day = [r for g in json.loads(raw)["groups"] for r in g["rows"]]
    row = next(r for r in day if r["id"] == got["action_id"])
    assert row["state"] == "can" and row["summary"] == "Forgot a way you asked for something."
    assert row["what"] == "answered a suggestion: a way you asked for something", "never an id or inner name"
    status, raw = await _asgi_post(app, f"/undo/{got['action_id']}", {})
    assert status == 200, raw
    assert [w for w, *_ in _examples(app)] == [RENAME]
    assert RENAME in await _ask_step(app, RENAME_LATER)


@pytest.mark.asyncio
async def test_forget_all_takes_every_one_and_asks_twice_on_the_page(desk):
    app, ws = desk
    for n in range(3):
        await _reply_seam(app, ws, f"rename these files: f{n}.txt becomes g{n}.txt", ran=["rename_file"], turn=str(n))
    every = [i for i in (await _inbox(app))["items"] if i["kind"] == C.KIND_ASKED and i["extra"].get("all")]
    assert len(every) == 1 and every[0]["decline"]["confirm"] is True
    status, raw = await _asgi_post(app, every[0]["decline"]["path"], {})
    got = json.loads(raw)
    assert status == 200 and got["forgotten"] == 3 and "Undo is in Activity" in got["note"]
    assert not _examples(app)
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER)
    # One Undo for all three; one kept again since is not doubled.
    await _reply_seam(app, ws, "rename these files: f0.txt becomes g0.txt", ran=["rename_file"], turn="again")
    status, raw = await _asgi_post(app, f"/undo/{got['action_id']}", {})
    assert status == 200, raw
    assert sorted(w for w, *_ in _examples(app)) == [f"rename these files: f{n}.txt becomes g{n}.txt" for n in range(3)]


@pytest.mark.asyncio
async def test_chat_forgets_through_the_items_own_route_and_is_told_no_words_outside_local_only(desk):
    app, ws = desk
    await _reply_seam(app, ws, RENAME, ran=["rename_file"])
    listed = await IT.SuggestionListTool(app.state.platform).execute({}, None)
    assert listed.ok and IT.ASKED_HEAD in listed.output
    assert RENAME not in listed.output, "a turn that leaves this network is told what did it, not the words"
    assert "was done with" in listed.output
    eid = next(r["id"] for r in listed.data["suggestions"] if r["kind"] == C.KIND_ASKED and r["id"] != "asked:all")
    got = await IT.SuggestionAnswerTool(app.state.platform).execute({"id": eid, "answer": "decline"}, None)
    assert got.ok, got.error
    assert not _examples(app)
    assert IT.LIST in IT.suggestion_tools_for("forget how I asked for renaming files")
    assert IT.ANSWER in IT.suggestion_tools_for("please forget the way I ask for invoices")
    assert IT.suggestion_tools_for("what have you learned about how I ask?") == [IT.LIST]
    assert not IT.suggestion_tools_for("forget it, rename the files")


@pytest.mark.asyncio
async def test_the_examples_wait_for_nothing(desk):
    app, ws = desk
    await _reply_seam(app, ws, RENAME, ran=["rename_file"])
    inbox = await _inbox(app)
    group = [g for g in inbox["groups"] if g["kind"] == C.KIND_ASKED][0]
    assert group["quiet"] is True and group["count"] == 1
    assert inbox["total"] == 0, "a kept way of asking is not a suggestion waiting for an answer"


# =========================================================================== #
# 5. the caps hold
# =========================================================================== #
def test_the_caps_hold(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    eng = app.state.platform.engine
    monkeypatch.setattr(L, "EXAMPLES_MAX", 5)
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for n in range(8):
        L.keep_example(eng, words=f"rename these files number {n} into order", tools=["rename_file"], folder="",
                       now=t0 + timedelta(minutes=n))
    words = [r[0] for r in _rows(app, "askedexample", "words")]
    assert len(words) == 5 and words[0].endswith("3 into order"), "the oldest go"
    assert len(L.closest(eng, "rename these files into order", provider="", stays_here=True, limit=99)) == 0,         "no provider named: none"
    with session_scope(eng) as db:
        db.exec(sql("UPDATE askedexample SET provider = 'mock'"))
        db.commit()
    assert len(L.closest(eng, "rename these files into order", provider="mock", stays_here=True,
                         limit=99)) == L.EXAMPLES_SHOWN == 3

    monkeypatch.setattr(L, "LIST_MAX", 2)
    for n in range(4):
        for turn in ("a", "b"):
            L.keep_went_wrong(eng, source="no_place", feature=f"tool_{n}", why="budget", words=MERGE_ASKS[0],
                              reply_key=f"{n}{turn}", now=datetime.now(timezone.utc))
    views, total = L.waiting(eng)
    assert len(views) == 2 and total == 4, "listed up to the inbox's cap; the total is real"
    from iron_jarvis.capability_search import misses as M

    assert L.LIST_AT == M.LIST_AT == 2 and C.PER_KIND == M.LIST_MAX == 30


def test_old_misses_go_and_the_count_stays(tmp_path):
    app = create_app(str(tmp_path / "home"))
    eng = app.state.platform.engine
    old = datetime.now(timezone.utc) - timedelta(days=L.KEEP_DAYS + 5)
    L.keep_went_wrong(eng, source="no_place", feature="x", why="budget", words="w one", reply_key="1", now=old)
    L.keep_went_wrong(eng, source="no_place", feature="x", why="budget", words="w two", reply_key="2")
    assert [r[0] for r in _rows(app, "wentwrong", "words")] == ["w two"]
    assert _rows(app, "wentwronggroup", "count") == [(2,)]


def test_a_secret_in_the_words_is_masked_before_it_is_kept(tmp_path):
    app = create_app(str(tmp_path / "home"))
    eng = app.state.platform.engine
    fill = "Fake" + "Example" + "0123456789" + "NotReal"
    fake = "gl" + "pat-" + fill[:20]
    L.keep_example(eng, words=f"rename the files with key {fake} please", tools=["rename_file"])
    L.keep_went_wrong(eng, source="report", words=f"use key {fake} to merge", reply_key="r")
    for row in _rows(app, "askedexample", "words") + _rows(app, "wentwrong", "words"):
        assert fill[:20] not in row[0], row


def test_the_page_presses_only_these_routes():
    src = (Path(__file__).resolve().parents[1] / "dashboard" / "lib" / "improvements.ts").read_text(encoding="utf-8")
    src = src.replace("\r\n", "\n")
    assert "^/capability/went-wrong/${ID}/(note|decline)$" in src
    assert "^/capability/examples/${ID}/forget$" in src
    assert "capability\\/examples\\/forget-all$" in src


def test_a_report_any_record_says_is_or_may_be_local_only_or_from_the_phone_is_never_a_miss():
    """The guard itself (the route's gather usually keeps no words for such
    a chat, so this pins the guard, not the gather)."""
    from iron_jarvis.agents import fix_request_reply as FRR

    def g(**kw):
        return FRR.ReplyGathered(version="x", os="y", asked="merge these into one PDF", **kw)

    assert FRR.miss_of_report(g()) == ("", "report", "merge these into one PDF")
    assert FRR.miss_of_report(g(local_only=FRR.LOCAL)) is None
    assert FRR.miss_of_report(g(local_only=FRR.UNKNOWN)) is None
    assert FRR.miss_of_report(g(local_only_reply=True)) is None
    assert FRR.miss_of_report(g(phone=True)) is None
    picks = [{"v": 1, "state": "answered", "picks": [{"id": "pdf_arrange", "got": "none", "why": "budget"}]}]
    assert FRR.miss_of_report(g(understood=picks))[0] == "pdf_arrange"


# =========================================================================== #
# review 1
# =========================================================================== #
class _Down:
    """The step's own provider, down for a moment (the case that fails over)."""

    def __init__(self, provider: str) -> None:
        self.provider, self.model, self.calls, self.seen = provider, "m", 0, []

    async def complete(self, *, system, messages, tools):
        from iron_jarvis.providers.adapters.base import ProviderError

        self.calls += 1
        self.seen.append(str(getattr(messages[-1], "content", "")))
        raise ProviderError("overloaded", transient=True)


class _Elsewhere:
    """Another connected provider: records every message it is sent."""

    def __init__(self, provider: str) -> None:
        self.provider, self.model, self.seen = provider, "m", []

    async def complete(self, *, system, messages, tools):
        self.seen.append(str(getattr(messages[-1], "content", "")))
        return LLMResponse(text="[]", tool_calls=[], usage={})


class _Manager:
    def __init__(self, adapters):
        self.adapters = adapters

    def available(self, provider):
        return provider in self.adapters

    def has_available_api_provider(self):
        return True

    def get(self, provider, model=None):
        return self.adapters[provider]


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", ["", "openai"])
async def test_kept_examples_never_reach_another_provider_through_failover(desk, monkeypatch, picked):
    """BLOCKING 1: with no pick the step's call goes to the default provider;
    when that is down the router fails over sideways. Kept examples go only
    to a call HELD to the one provider they were kept from."""
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.providers.router import ModelRouter
    import iron_jarvis.capability_search.task_step as TS

    app, ws = desk
    platform = app.state.platform
    L.keep_example(platform.engine, words=RENAME, tools=["rename_file"], folder="", provider="openai", stays_here=False)
    down, other = _Down("openai"), _Elsewhere("anthropic")
    router = ModelRouter(_Manager({"openai": down, "anthropic": other}), "openai", EventBus(),
                         strict_pin=lambda: False)
    monkeypatch.setattr(platform, "router", router)
    monkeypatch.setattr(platform.config, "default_provider", "openai")
    monkeypatch.setattr(TS, "leaves_network", lambda *a, **k: True)
    body = SimpleNamespace(messages=[{"role": "user", "content": RENAME_LATER}], attachments=[], thread_files=[],
                           workspace_dir="")
    why: dict = {}
    got = await RT.route_request(SimpleNamespace(platform=platform), body, picked, "", why=why)
    assert down.calls >= 1 and RENAME in down.seen[0], "the provider the example came from was shown it"
    assert not any(RENAME in m for m in other.seen), "a kept example reached another provider"
    assert got is None and why.get("failed") == RT.FAILED_ERROR and not other.seen, \
        "a call carrying examples is held: it is not retried elsewhere"


@pytest.mark.asyncio
async def test_no_named_provider_means_no_examples(desk, monkeypatch):
    app, ws = desk
    platform = app.state.platform
    L.keep_example(platform.engine, words=RENAME, tools=["rename_file"], folder="", provider="auto", stays_here=True)
    monkeypatch.setattr(platform.config, "default_provider", "auto")
    assert RT.held_provider(platform, "") == "" and RT.held_provider(platform, "auto") == ""
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER, provider="")
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER, provider="auto")
    assert await RT.kept_examples(platform, RENAME_LATER, {}, "", "") == []


def _thread(app, folder: str = "", local_only: bool = False) -> str:
    from iron_jarvis.core.models import ChatThreadRecord

    setup: dict = {}
    if folder:
        setup["workspace_dir"] = folder
    if local_only:
        setup["local_only"] = True
    with session_scope(app.state.platform.engine) as db:
        rec = ChatThreadRecord(title="t", messages_json="[]", setup_json=json.dumps(setup) if setup else "")
        db.add(rec)
        db.commit()
        return rec.id


@pytest.mark.asyncio
async def test_a_chat_switched_to_local_only_later_feeds_the_step_nothing(desk, monkeypatch):
    """SHOULD 3: an example kept before its chat was switched to Local only
    is never shown again (and none at all when that cannot be read)."""
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.providers import egress

    app, ws = desk
    eng = app.state.platform.engine
    tid = _thread(app)
    L.keep_example(eng, words=RENAME, tools=["rename_file"], provider="mock", thread_id=tid)
    assert RENAME in await _ask_step(app, RENAME_LATER)
    with session_scope(eng) as db:
        rec = db.get(ChatThreadRecord, tid)
        rec.setup_json = json.dumps({"local_only": True})
        db.add(rec)
        db.commit()
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER)
    with session_scope(eng) as db:
        rec = db.get(ChatThreadRecord, tid)
        rec.setup_json = ""
        db.add(rec)
        db.commit()
    assert RENAME in await _ask_step(app, RENAME_LATER)
    monkeypatch.setattr(egress, "local_only_thread_ids", lambda engine: None)
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER), "unreadable: none (fail closed)"


ALPHA, BETA = r"D:\Clients\Alpha", r"D:\Clients\Beta"


@pytest.mark.asyncio
async def test_another_clients_way_of_asking_is_never_shown_in_a_clients_folder(desk, monkeypatch):
    """SHOULD 2: kept examples go through the client wall of the turn in
    flight (fail closed)."""
    from iron_jarvis.workmap import keys
    from iron_jarvis.workmap.clients import ClientRoot, store, wall
    from iron_jarvis.workmap.clients import names as client_names

    app, ws = desk
    eng = app.state.platform.engine

    def _k(folder):
        return keys.folder_key(keys.home_folder(folder))

    a, b = "client_0000000000a1", "client_0000000000b1"
    cmap = store.ClientMap(
        version=1,
        confirmed=(ClientRoot(a, "Alpha", _k(ALPHA), ALPHA), ClientRoot(b, "Beta", _k(BETA), BETA)),
        waiting=(),
        names={a: ("Alpha", client_names.signature("Alpha"), ()), b: ("Beta", client_names.signature("Beta"), ())},
        waiting_names={},
    )
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)
    in_alpha, in_beta = _thread(app, ALPHA + r"\2026"), _thread(app, BETA + r"\2026")
    L.keep_example(eng, words="rename these files: a1.txt becomes alpha.txt", tools=["rename_file"],
                   provider="mock", thread_id=in_alpha)
    L.keep_example(eng, words="rename these files: b1.txt becomes beta.txt", tools=["rename_file"],
                   provider="mock", thread_id=in_beta)

    async def shown_in(folder: str) -> str:
        with wall.turn_scope(wall.turn_wall(eng, folder, RENAME_LATER)):
            return await _ask_step(app, RENAME_LATER)

    alpha = await shown_in(ALPHA + r"\2026")
    assert "alpha.txt" in alpha and "beta.txt" not in alpha
    beta = await shown_in(BETA)
    assert "beta.txt" in beta and "alpha.txt" not in beta
    monkeypatch.setattr(wall, "tell_passages", lambda *a, **k: None)
    assert RT.EXAMPLES_LEAD not in await shown_in(ALPHA), "the wall unreadable: none (fail closed)"


def test_a_feature_this_pc_lacks_is_no_miss_and_a_tool_is_never_shown_by_its_inner_name():
    """SHOULDs 5 and 6."""
    assert "unknown" not in L.NO_PLACE_MISSES
    rec = {"v": 1, "state": "answered", "picks": [{"id": "x_tool", "kind": "tool", "got": "none", "why": "unknown"}]}
    assert L.no_place_misses(rec) == []
    it = C.asked_item({"id": "e1", "words": "tidy the notes folder", "tools": ["process_start", "list_files"],
                       "at": "2026-12-01T00:00:00"}, {"list_files": "List the files in a folder"})
    assert it["title"] == "“tidy the notes folder” was done with: a tool of Iron Jarvis, List the files in a folder"
    assert "process start" not in json.dumps(it)


# =========================================================================== #
# review 2
# =========================================================================== #
def _two_clients(app, monkeypatch):
    """Two made-up confirmed clients, each with its own folder; returns the
    step's message as a turn in *folder* sees it."""
    from iron_jarvis.workmap import keys
    from iron_jarvis.workmap.clients import ClientRoot, store, wall
    from iron_jarvis.workmap.clients import names as client_names

    eng = app.state.platform.engine

    def _k(folder):
        return keys.folder_key(keys.home_folder(folder))

    a, b = "client_0000000000a1", "client_0000000000b1"
    cmap = store.ClientMap(
        version=1,
        confirmed=(ClientRoot(a, "Alpha", _k(ALPHA), ALPHA), ClientRoot(b, "Beta", _k(BETA), BETA)),
        waiting=(),
        names={a: ("Alpha", client_names.signature("Alpha"), ()), b: ("Beta", client_names.signature("Beta"), ())},
        waiting_names={},
    )
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)

    async def shown_in(folder: str) -> str:
        with wall.turn_scope(wall.turn_wall(eng, folder, RENAME_LATER)):
            return await _ask_step(app, RENAME_LATER)

    return shown_in


@pytest.mark.asyncio
async def test_a_new_chats_first_message_is_walled_by_its_folder(desk, monkeypatch):
    """Review 2: a new chat's first message has no thread id yet; the seam
    keeps the turn's folder, and the wall judges the example by it."""
    from iron_jarvis.workmap import keys

    app, ws = desk
    shown_in = _two_clients(app, monkeypatch)
    words = "rename these files: a1.txt becomes alpha.txt"
    body = SimpleNamespace(messages=[{"role": "user", "content": words}], thread_id="", turn_id="first",
                           local_only=False, workspace_dir=ALPHA + r"\2026", project_id="")
    await CT.learn_from_reply(SimpleNamespace(platform=app.state.platform), body, None, understood=None,
                              tools_used=["rename_file"], trust_state={}, provider="mock", model="mock")
    assert _rows(app, "askedexample", "thread_id, folder") == [("", keys.home_folder(ALPHA + r"\2026"))]
    assert "alpha.txt" not in await shown_in(BETA + r"\2026"), "another client's words in this client's folder"
    assert "alpha.txt" in await shown_in(ALPHA + r"\2026")


@pytest.mark.asyncio
async def test_an_example_with_neither_a_folder_nor_a_chat_is_never_shown(desk):
    app, ws = desk
    L.keep_example(app.state.platform.engine, words=RENAME, tools=["rename_file"], provider="mock")
    assert _rows(app, "askedexample", "thread_id, folder") == [("", None)]
    assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER)


@LANES
@pytest.mark.asyncio
async def test_both_lanes_keep_the_turns_folder(desk, lane):
    from iron_jarvis.workmap import keys

    app, ws = desk
    model = Model([_call(1, "rename_file", path="f0.txt", new_path="first.txt"), "Done."])
    await _lane(app, ws, lane, RENAME, model)
    assert [f for (f,) in _rows(app, "askedexample", "folder")] == [keys.home_folder(str(ws))]


@pytest.mark.asyncio
@pytest.mark.parametrize("path,word", [("/capability/examples/{id}/forget", "id"),
                                       ("/capability/examples/forget-all", "all")])
async def test_a_forget_that_could_not_be_recorded_never_promises_undo(desk, monkeypatch, path, word):
    """Review 2 note: the note follows whether the forget was recorded."""
    from iron_jarvis.settings import page_records

    app, ws = desk
    await _reply_seam(app, ws, RENAME, ran=["rename_file"])
    eid = _rows(app, "askedexample", "id")[0][0]
    monkeypatch.setattr(page_records, "journal_removal", lambda *a, **k: "")
    status, raw = await _asgi_post(app, path.format(id=eid), {})
    got = json.loads(raw)
    assert status == 200 and got["action_id"] == ""
    assert "Undo is in Activity" not in got["note"] and "can't be undone here" in got["note"]


@pytest.mark.asyncio
async def test_a_wall_that_failed_closed_shows_no_example_even_in_its_own_folder(desk, monkeypatch):
    from iron_jarvis.workmap import keys
    from iron_jarvis.workmap.clients import TurnWall, wall

    app, ws = desk
    _two_clients(app, monkeypatch)
    L.keep_example(app.state.platform.engine, words=RENAME, tools=["rename_file"], provider="mock",
                   folder=ALPHA)
    shut = TurnWall(ok=False, folder_key=keys.folder_key(keys.home_folder(ALPHA)))
    with wall.turn_scope(shut):
        assert RT.EXAMPLES_LEAD not in await _ask_step(app, RENAME_LATER)
    with wall.turn_scope(wall.turn_wall(app.state.platform.engine, ALPHA, RENAME_LATER)):
        assert RENAME in await _ask_step(app, RENAME_LATER), "the control: its own client's folder sees it"
