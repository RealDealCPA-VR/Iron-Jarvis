"""H-40 part A: a chat in one client's folder never ACTS on another client's
task, and never names it.

The H-38 validator's probe, in Larkspur's chat, pressed Start anyway on
Mossgiel's agent task (an agent's queued task held for its account) and
named it: ``resolve_answer_task`` found agents' queued tasks by their id or
their words with no client wall, and listed them on a miss. Under Don't ask
the answer runs with no card, so the wall is the only thing between the two.

Every chat tool that acts on a task, session, merge or change the user names
now finds it only among what the turn's client wall may be told, through ONE
helper (``records_day_wall.rows_told``): another client's target is neither
acted on nor named (one sentence that names nobody), and a list's numbers
count only the rows this chat is told.

Two made-up clients, Larkspur and Mossgiel, through the REAL wall (as the
chat lanes build it). No test reaches a real model, coding tool or GitHub.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from iron_jarvis.assignments.store import forecast_of
from iron_jarvis.harness import night as N
from iron_jarvis.settings import records_build as RB
from iron_jarvis.workmap.clients import wall
from tests.test_chat_history_tools_v14350 import _ctx
from tests.test_h36_tools_wall import _clients, _in_larkspur

pytestmark = pytest.mark.usefixtures("no_network")

OTHER_CLIENTS = "from other clients' work"
RESET = "2030-01-01T20:40:00Z"


def _agent_held() -> dict:
    return {"words": "Work Max has 2% left.", "held": True, "account": "c-work", "account_name": "Work Max",
            "resets_at": RESET}


def _said(res) -> str:
    return (res.output or "") + (res.error or "") + json.dumps(res.data or {})


def _agent_task(p, folder, words: str):
    rec, _ = p.assignments.create("builder", words, payload={"workspace_root": str(folder)})
    assert p.assignments.set_forecast(rec.id, _agent_held()) is not None
    return rec


def _choice(p, rec) -> "str | None":
    return forecast_of(p.assignments.get(rec.id)).get("choice")


# --------------------------------------------------------------------------- #
# night_task_answer on an agent's queued task (the validator's probe)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_an_answer_never_acts_on_nor_names_another_clients_agent_task(tmp_path):
    """The probe: in Larkspur's chat, Mossgiel's held agent task is never
    answered, by its words or its id, and never named, on a miss either."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    moss = _agent_task(p, c.moss, "Glaze the kiln shelf notes")
    lark = _agent_task(p, c.lark, "Trim the hedge plan")
    tool = p.registry.get("night_task_answer")
    with _in_larkspur(p, c, "start the kiln task anyway"):
        miss = await tool.execute({"task": "zzz", "answer": "start_anyway"}, _ctx(p, c.lark))
        by_words = await tool.execute({"task": "kiln shelf", "answer": "start_anyway"}, _ctx(p, c.lark))
        by_id = await tool.execute({"task": moss.id, "answer": "start_anyway"}, _ctx(p, c.lark))
    for res in (miss, by_words, by_id):
        said = _said(res)
        assert not res.ok and "kiln" not in said.lower() and "Mossgiel" not in said and moss.id not in said, said
        assert OTHER_CLIENTS in said, said
    assert _choice(p, moss) is None, "Mossgiel's task was answered from Larkspur's chat"
    # Larkspur's own held task is named on the miss, as before.
    assert "Trim the hedge plan" in miss.error, miss.error
    # The owner's own screen still finds Mossgiel's.
    with wall.owner_screen():
        miss = await tool.execute({"task": "zzz", "answer": "start_anyway"}, _ctx(p, c.lark))
    assert "Glaze the kiln shelf notes" in miss.error, miss.error
    assert _choice(p, lark) is None


@pytest.mark.asyncio
async def test_words_each_clients_agent_task_holds_answer_this_clients_alone(tmp_path):
    """"notes" is in a held agent task of each client: in Larkspur's chat
    only Larkspur's is a match (no "more than one" list naming Mossgiel's)."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    moss = _agent_task(p, c.moss, "Glaze the kiln shelf notes")
    lark = _agent_task(p, c.lark, "Trim the hedge notes")
    tool = p.registry.get("night_task_answer")
    with _in_larkspur(p, c, "start the notes task anyway"):
        res = await tool.execute({"task": "notes", "answer": "start_anyway"}, _ctx(p, c.lark))
    said = _said(res)
    assert res.ok and "Trim the hedge notes" in res.output, said
    assert "kiln" not in said.lower() and "Mossgiel" not in said, said
    assert _choice(p, lark) == "anyway" and _choice(p, moss) is None


# --------------------------------------------------------------------------- #
# night_task_move: "number 1 of 3" counts only this chat's tasks
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_moved_tasks_place_counts_only_this_clients_tasks(tmp_path):
    """Tonight: Larkspur's hedge, Mossgiel's kiln, Larkspur's fence. "up"
    on the fence moves it past what this chat cannot see: it is number 1 of
    2, never "number 2 of 3", and the card says the same."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    hedge = N.add_task(p.engine, folder=str(c.lark), words="Trim the hedge plan")
    N.add_task(p.engine, folder=str(c.moss), words="Glaze the kiln shelf notes")
    fence = N.add_task(p.engine, folder=str(c.lark), words="Paint the fence list")
    tool = p.registry.get("night_task_move")
    with _in_larkspur(p, c, "move the fence task up"):
        res = await tool.execute({"task": "fence", "to": "up"}, _ctx(p, c.lark))
    said = _said(res)
    assert res.ok and "number 1 of 2" in res.output, said
    assert "of 3" not in said and "kiln" not in said.lower() and "Mossgiel" not in said, said
    card = res.data["record_change"]
    assert card["old"] == "number 2 of 2" and card["new"] == "number 1 of 2", card
    ids = [t["id"] for t in N.rows_in(p.engine, N.QUEUED)]
    assert ids.index(fence["id"]) < ids.index(hedge["id"]), ids
    # Already first among this chat's tasks: said so, counted the same way.
    with _in_larkspur(p, c, "move the fence task to the top"):
        res = await tool.execute({"task": "fence", "to": "top"}, _ctx(p, c.lark))
    assert res.ok and "number 1 of 2" in res.output and "of 3" not in res.output, _said(res)


# --------------------------------------------------------------------------- #
# coding_session_sealed: the tool itself, with a session of each client
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_the_sealed_room_switch_never_finds_another_clients_session(tmp_path):
    from tests.test_h38_tools_wall import _code_session
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    moss = _code_session(p, c.moss, "Kiln glaze trials", pr=False)
    _code_session(p, c.lark, "Hedge plan", pr=False)
    tool = p.registry.get("coding_session_sealed")
    ctx = SimpleNamespace(thread_id="")
    with _in_larkspur(p, c, "turn the sealed room on for the kiln session"):
        by_words = await tool.execute({"session": "Kiln", "on": True}, ctx)
        by_id = await tool.execute({"session": moss, "on": True}, ctx)
    for res in (by_words, by_id):
        said = _said(res)
        assert not res.ok and "Kiln" not in said and "Mossgiel" not in said, said
        assert OTHER_CLIENTS in said, said


# --------------------------------------------------------------------------- #
# Through the permission layer, under Don't ask: the real stream lane
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("whose", ["moss", "lark"])
async def test_under_dont_ask_a_clients_chat_never_answers_another_clients_task(tmp_path, whose):
    """A chat in Larkspur's folder, Don't ask: the model answers a held
    agent task by its id. Mossgiel's is never answered nor named; Larkspur's
    own is answered with no card (so Don't ask really acts here)."""
    from iron_jarvis.daemon.app import create_app
    from tests.test_chat_approvals_v1187 import _drive_stream
    from tests.test_records_build_v14380 import _seen_cards, _words
    from tests.test_settings_chat_tools_v1321 import _body, _calls_stream

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    c = _clients(p, tmp_path)
    moss = _agent_task(p, c.moss, "Glaze the kiln shelf notes")
    lark = _agent_task(p, c.lark, "Trim the hedge plan")
    target = moss if whose == "moss" else lark
    p.router.stream = _calls_stream([("night_task_answer", {"task": target.id, "answer": "start_anyway"})])
    seen: list[dict] = []
    frames = await _drive_stream(app, _body("start that task anyway", mode="yolo", workspace_dir=str(c.lark)),
                                 await _seen_cards(app, seen))
    assert seen == [], "Don't ask shows no card for an answer"
    (out,) = _words(frames, "night_task_answer")
    if whose == "moss":
        assert _choice(p, moss) is None, "Mossgiel's task was answered from Larkspur's chat"
        assert "kiln" not in out.lower() and "Mossgiel" not in out and OTHER_CLIENTS in out, out
    else:
        assert _choice(p, lark) == "anyway", out
        assert "Trim the hedge plan" in out, out


# --------------------------------------------------------------------------- #
# night_issues_set's set_aside: an issue waiting on Tonight, by its number
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_setting_aside_an_issue_never_acts_on_nor_names_another_clients_folder(tmp_path, monkeypatch):
    """Issue #7 waits in each client's folder: in Larkspur's chat "set aside
    issue 7" is Larkspur's alone (no "more than one folder" list naming
    Mossgiel's), and #8, waiting only in Mossgiel's, is never set aside."""
    from iron_jarvis.daemon.routes import night_issues as NI
    from iron_jarvis.harness import github_issues as GI
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    waiting = [{"id": "gh_moss_7", "folder": str(c.moss), "number": 7, "title": "Kiln shelf", "labelled_by": "ana"},
               {"id": "gh_lark_7", "folder": str(c.lark), "number": 7, "title": "Hedge", "labelled_by": "ana"},
               {"id": "gh_moss_8", "folder": str(c.moss), "number": 8, "title": "Kiln door", "labelled_by": "ana"}]
    monkeypatch.setattr(GI, "offers", lambda engine: list(waiting))
    answered: list[str] = []

    async def answer(d, issue_id, queue):
        answered.append(issue_id)

    monkeypatch.setattr(NI, "answer_offer", answer)
    tool = p.registry.get("night_issues_set")
    with _in_larkspur(p, c, "set aside issue 7"):
        seven = await tool.execute({"set_aside": 7}, _ctx(p, c.lark))
        eight = await tool.execute({"set_aside": 8}, _ctx(p, c.lark))
    assert seven.ok and str(c.lark) in seven.output and str(c.moss) not in _said(seven), _said(seven)
    said = _said(eight)
    assert not eight.ok and str(c.moss) not in said and "Kiln" not in said and OTHER_CLIENTS in said, said
    assert answered == ["gh_lark_7"], answered


# --------------------------------------------------------------------------- #
# An agent's task queued from a CHAT (assign_work: source "agent:chat")
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["saved_chat", "unsaved_chat", "older_row"])
async def test_a_task_queued_from_another_clients_chat_is_never_answered_nor_named(tmp_path, asked):
    """H-40 review: assign_work in a chat stores source "agent:chat", with no
    folder of its own and usually no project. Queued from Mossgiel's chat
    (a saved chat in Mossgiel's folder, or an unsaved one working there),
    Larkspur's chat never answers it nor names it. A row queued from a chat
    before the chat was recorded is never told in a walled chat. Larkspur's
    own chat-queued task is still answered."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id="chat_moss", title="Glaze orders",
                                setup_json=json.dumps({"workspace_dir": str(c.moss)})))
        db.commit()
    queue = p.registry.get("assign_work")
    if asked == "saved_chat":  # the chat decides: the call's own folder is nobody's
        res = await queue.execute({"agent": "builder", "task": "Glaze the kiln shelf notes"},
                                  _ctx(p, c.plain, thread_id="chat_moss"))
        assert res.ok, res.error
        moss = p.assignments.get(res.data["assignment_id"])
    elif asked == "unsaved_chat":  # no saved chat: the folder it worked in decides
        res = await queue.execute({"agent": "builder", "task": "Glaze the kiln shelf notes"}, _ctx(p, c.moss))
        assert res.ok, res.error
        moss = p.assignments.get(res.data["assignment_id"])
    else:
        moss, _ = p.assignments.create("builder", "Glaze the kiln shelf notes", source="agent:chat")
    assert moss.source == "agent:chat", moss.source
    assert p.assignments.set_forecast(moss.id, _agent_held()) is not None
    res = await queue.execute({"agent": "builder", "task": "Trim the hedge plan"}, _ctx(p, c.lark))
    lark = p.assignments.get(res.data["assignment_id"])
    assert p.assignments.set_forecast(lark.id, _agent_held()) is not None
    tool = p.registry.get("night_task_answer")
    with _in_larkspur(p, c, "start the kiln task anyway"):
        by_words = await tool.execute({"task": "kiln shelf", "answer": "start_anyway"}, _ctx(p, c.lark))
        by_id = await tool.execute({"task": moss.id, "answer": "start_anyway"}, _ctx(p, c.lark))
        miss = await tool.execute({"task": "zzz", "answer": "start_anyway"}, _ctx(p, c.lark))
    for one in (by_words, by_id, miss):
        said = _said(one)
        assert not one.ok and "kiln" not in said.lower() and "Mossgiel" not in said and moss.id not in said, said
    assert _choice(p, moss) is None, "a task queued from Mossgiel's chat was answered from Larkspur's"
    assert "Trim the hedge plan" in miss.error, miss.error
    with _in_larkspur(p, c, "start the hedge task anyway"):
        own = await tool.execute({"task": "hedge plan", "answer": "start_anyway"}, _ctx(p, c.lark))
    assert own.ok and _choice(p, lark) == "anyway", _said(own)


# --------------------------------------------------------------------------- #
# An older chat-queued task (no chat kept with it): honest words, and a PC
# with no clients still answers it from chat
# --------------------------------------------------------------------------- #

FOR_CLIENTS = "for clients"


def _older_chat_task(p, words: str, *, retried: bool = False):
    """A task queued from a chat before the chat was kept with it (source
    "agent:chat", nothing recorded), or a retried copy of one."""
    rec, _ = p.assignments.create("builder", words, source="agent:chat")
    if retried:
        assert p.assignments.cancel(rec.id) is not None
        rec = p.assignments.retry(rec.id)
        assert rec is not None and rec.source.startswith("retry:"), rec
    assert p.assignments.set_forecast(rec.id, _agent_held()) is not None
    return rec


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["words", "id"])
async def test_with_no_clients_an_older_chat_task_is_still_answered_from_chat(tmp_path, by):
    """H-40 review: on a PC with no clients nothing is any client's work, so
    a task queued from a chat before the chat was kept is answered from a
    chat as before, and nobody hears it was left out "for clients"."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    plain = tmp_path / "Odd jobs"
    plain.mkdir()
    old = _older_chat_task(p, "Glaze the kiln shelf notes")
    tool = p.registry.get("night_task_answer")
    with wall.turn_scope(wall.turn_wall(p.engine, str(plain), "start the kiln task anyway")):
        res = await tool.execute({"task": "kiln shelf" if by == "words" else old.id, "answer": "start_anyway"},
                                 _ctx(p, plain))
    said = _said(res)
    assert res.ok and _choice(p, old) == "anyway", said
    assert FOR_CLIENTS not in said and OTHER_CLIENTS not in said, said


@pytest.mark.asyncio
@pytest.mark.parametrize("retried", [False, True])
async def test_in_a_clients_chat_an_older_chat_task_is_left_out_in_honest_words(tmp_path, retried):
    """With clients, a task queued from a chat before the chat was kept (or
    a retried copy of one) could be any client's: it is never answered nor
    named in a client's chat, and the one sentence says what it is and
    where to answer it, never that it is "from other clients' work"."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    old = _older_chat_task(p, "Glaze the kiln shelf notes", retried=retried)
    tool = p.registry.get("night_task_answer")
    with _in_larkspur(p, c, "start the kiln task anyway"):
        by_words = await tool.execute({"task": "kiln shelf", "answer": "start_anyway"}, _ctx(p, c.lark))
        by_id = await tool.execute({"task": old.id, "answer": "start_anyway"}, _ctx(p, c.lark))
    for res in (by_words, by_id):
        said = _said(res)
        assert not res.ok and "kiln" not in said.lower() and old.id not in said, said
        assert RB.older_chat_words(1) in said, said
        assert OTHER_CLIENTS not in said and FOR_CLIENTS not in said, said
    assert _choice(p, old) is None, "a task of unknown client was answered from Larkspur's chat"


@pytest.mark.asyncio
async def test_a_runs_task_asked_in_another_clients_chat_is_never_answered(tmp_path):
    """An agent run queued the task (source agent:<run>) while working for
    Mossgiel's saved chat; the run's own folder belongs to nobody. The chat
    it was asked in decides: Larkspur's chat never answers it."""
    from iron_jarvis.assignments.tools import ASKED_IN_THREAD
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id="chat_moss", title="Glaze orders",
                                setup_json=json.dumps({"workspace_dir": str(c.moss)})))
        db.commit()
    moss, _ = p.assignments.create("builder", "Glaze the kiln shelf notes", source="agent:run_nobody",
                                   payload={ASKED_IN_THREAD: "chat_moss"})
    assert p.assignments.set_forecast(moss.id, _agent_held()) is not None
    tool = p.registry.get("night_task_answer")
    with _in_larkspur(p, c, "start the kiln task anyway"):
        res = await tool.execute({"task": "kiln shelf", "answer": "start_anyway"}, _ctx(p, c.lark))
    said = _said(res)
    assert not res.ok and "kiln" not in said.lower() and OTHER_CLIENTS in said, said
    assert _choice(p, moss) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["words", "id"])
@pytest.mark.parametrize("words", ["Glaze the Mossgiel kiln shelf notes", "Glaze the kiln shelf notes"])
async def test_a_name_only_client_keeps_an_older_chat_task_out_of_a_plain_chat(tmp_path, by, words):
    """H-40 review round 3: a confirmed client with no folder is still a
    client. The PC is not "with no clients", so a task queued from a chat
    before the chat was kept (whose words name that client or not: it could
    be that client's either way) is neither answered nor named in a plain
    folder's chat (by its words, its id, or on a miss); the one sentence
    says what it is and where to answer it."""
    from iron_jarvis.workmap.clients import store as client_store
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    client_store.create(p, name="Mossgiel")
    plain = tmp_path / "Odd jobs"
    plain.mkdir()
    old = _older_chat_task(p, words)
    tool = p.registry.get("night_task_answer")
    with wall.turn_scope(wall.turn_wall(p.engine, str(plain), "start the kiln task anyway")):
        res = await tool.execute({"task": "kiln shelf" if by == "words" else old.id, "answer": "start_anyway"},
                                 _ctx(p, plain))
        miss = await tool.execute({"task": "nothing like it", "answer": "start_anyway"}, _ctx(p, plain))
    for r in (res, miss):
        said = _said(r)
        assert "mossgiel" not in said.lower() and "kiln" not in said.lower() and old.id not in said, said
    assert not res.ok and RB.older_chat_words(1) in _said(res), _said(res)
    assert _choice(p, old) is None, "a name-only client's task was answered from a plain chat"
