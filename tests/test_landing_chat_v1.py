"""25-c (R5.17): MERGE FROM CHAT — ``night_land_preview``, ``night_land``,
``night_land_undo`` (``settings/records_merge``), and the phone's morning
line.

Driven through the REAL app factory, the REAL stream lane (``/chat/stream``:
the approval card, the registry's gate) and the REAL POST lane, on a scratch
repository with real git. Only the chat's own model is scripted (it calls
``night_land``).

Pinned:
* chat arms the merge for an order to merge coding work ("merge last night's
  work"), only the preview for a question, the Undo for "undo the merge",
  and nothing for an everyday merge ("merge these PDFs", "merge cells");
* BOTH chat lanes give the same card: the stream lane's approval card IS the
  preview (its words, and the landings in full, in every level: Don't ask
  and Auto too); the POST lane, made to run it, says "NOT RUN" with the same
  words and merges nothing; Deny merges nothing;
* a yes merges EXACTLY the listed heads (the night's task and the session
  named), and a head that moved after the card is refused with nothing
  merged; a call with no card merges nothing;
* the Undo from chat asks on its card (its plan in words) and puts the
  branch back;
* the phone's morning message says "2 passed: merge them in the app." and
  merges nothing (D-25.2); from a paired phone the merge is held.

A scratch home; never the running app, a model or a coding tool.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.daemon.routes import merge_any as MA
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import landing as L
from iron_jarvis.harness import night_morning as M
from iron_jarvis.phone import allowed as PA
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.settings import records as REC
from iron_jarvis.settings import records_build as RB
from iron_jarvis.settings import records_merge as RM
from iron_jarvis.tools.base import ToolContext
from tests.test_build_git_v1375 import git, make_repo, no_real_gh
from tests.test_chat_turn_stop_v1241 import _asgi_post, _drive_stream
from tests.test_landing_any_branch_v1 import NIGHT, code_branch, keep_command, land_count, night_task, summary

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]

ASK = "merge last night's work and my coding session's branch"
TURN = "turn-merge-chat"


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    no_real_gh(monkeypatch)


@pytest.fixture()
def app(tmp_path):
    from iron_jarvis.daemon.app import create_app

    return create_app(str(tmp_path / "home"))


@pytest.fixture()
def repo(tmp_path) -> Path:
    r = make_repo(tmp_path / "shop")
    (r / ".gitignore").write_bytes(b"__pycache__/\n")
    git("add", "-A", cwd=r)
    git("commit", "-q", "-m", "ignore caches", cwd=r)
    return r


PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_{n}(self):\n        self.assertTrue(True)\n"


async def world(app, repo: Path) -> dict:
    """A night with one passing task, and a Chat › Code session on its own
    branch that is not a night task."""
    keep_command(app, repo)
    night = await code_branch(app, repo, {"n.py": "N = 1\n", "test_n.py": PASSING.format(n="n")}, "Add n")
    tid = night_task(app, repo, night, "Add n", position=1)
    summary(app, [tid])
    code = await code_branch(app, repo, {"c.py": "C = 1\n", "test_c.py": PASSING.format(n="c")}, "Add c")
    return {"night": night, "task": tid, "code": code, "call": {"night": "last", "cards": [code["card"]]}}


async def expected(app, call: dict) -> tuple[str, dict]:
    out = await MA.look_now(app.state.d, call["cards"], call["night"], leave_fixes=True, put_back=False)
    return RM.preview_words(out) + "\n" + RM.PUSH_LINE, out


def _names(tools_: Any) -> list[str]:
    return [getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else "") for t in tools_ or []]


def chat_model(app, monkeypatch, call: dict) -> dict[str, Any]:
    """The chat's own model: while ``night_land`` is armed, round one calls
    it; later rounds say "Done."."""
    router = app.state.platform.router
    seen: dict[str, Any] = {"rounds": 0, "tools": []}

    async def stream(**kw):
        names = _names(kw.get("tools"))
        seen["tools"].append(names)
        i = seen["rounds"]
        seen["rounds"] += 1
        if i == 0 and RM.MERGE in names:
            resp = LLMResponse(text="", tool_calls=[ToolCall(id="m0", name=RM.MERGE, arguments=dict(call))])
        else:
            resp = LLMResponse(text="Done.")
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    monkeypatch.setattr(router, "stream", stream)
    return seen


async def run_stream(app, mode: str, decision: str) -> tuple[list, list]:
    order: list[dict] = []

    async def on_frame(ev, data):
        if ev == "approval":
            order.append(data)
            status, said = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": decision})
            assert status == 200, (mode, status, said)

    body = {"messages": [{"role": "user", "content": ASK}], "auto_tools": True, "approval_mode": mode,
            "turn_id": f"{TURN}-{mode}-{decision}", "mcp_cards": True}
    frames = await _drive_stream(app, body, on_frame)
    return frames, order


def _ctx(app, thread: str) -> ToolContext:
    p = app.state.platform
    return ToolContext(workspace=Path(p.config.home), session_id="chat", agent_run_id="r-25c", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id=thread)


# --------------------------------------------------------------------------- #
# arming
# --------------------------------------------------------------------------- #


def test_chat_arms_the_merge_for_coding_work_only():
    for text in ("merge last night's work", "land last night's work", "Merge all that passed",
                 "merge my coding session's branch into main", "merge my branches into main",
                 "merge what passed overnight", ASK):
        armed = REC.record_tools_for(text)
        assert RM.MERGE in armed and RM.PREVIEW in armed, text
        assert RM.MERGE in RB.build_tools_for(text), text
    for text in ("what would last night's merge do?", "which branches would merge into main?",
                 "What would be merged from last night?"):
        armed = REC.record_tools_for(text)
        assert RM.PREVIEW in armed and RM.MERGE not in armed, text
    for text in ("undo the merge", "reverse last night's merge", "roll back that merge"):
        assert RM.UNDO in REC.record_tools_for(text), text
    for text in ("merge these PDFs into one", "merge cells A1 to C1", "merge the two spreadsheets",
                 "we land at nine tonight", "merge the branch office contacts", "how do I merge two documents?",
                 "merge my notes from the meeting"):
        assert not set(RM.NAMES) & set(REC.record_tools_for(text)), text
    # A merge that names a session or a branch brings the board's reader,
    # which names the card of each one that can be merged; a night alone
    # does not need it.
    for text in ("merge my coding session's branch into main", "merge the Build › Code session's branch",
                 "which branches would merge into main?"):
        assert RM.BOARD in RB.build_tools_for(text), text
    assert RM.BOARD not in RB.build_tools_for("merge last night's work")
    assert RM.BOARD not in RB.build_tools_for("undo the merge")
    assert RB.TIERS[RM.MERGE] == REC.RECORD_TOOL_TIERS[RM.MERGE] == "ask"
    assert RB.TIERS[RM.UNDO] == REC.RECORD_TOOL_TIERS[RM.UNDO] == "ask"
    # A low-trust turn (page text, a file, an email) never merges or undoes.
    from iron_jarvis.core.trust import LOW_TRUST_DENY

    assert {RM.MERGE, RM.UNDO} <= LOW_TRUST_DENY and RM.PREVIEW not in LOW_TRUST_DENY
    assert RB.TIERS[RM.PREVIEW] == REC.RECORD_TOOL_TIERS[RM.PREVIEW] == "allow"
    # D-25.2: from a paired phone (and a destination's message) it is held.
    assert PA.PHONE_HELD_TOOLS[RM.MERGE] == PA.PHONE_HELD_TOOLS[RM.UNDO]
    assert RM.PREVIEW in PA.PHONE_SAFE_RECORD_TOOLS


# --------------------------------------------------------------------------- #
# both lanes give the same card; a yes merges exactly the listed heads
# --------------------------------------------------------------------------- #


async def test_both_lanes_give_the_same_card_and_a_yes_merges_exactly_the_listed_heads(app, repo, monkeypatch):
    w = await world(app, repo)
    words, out = await expected(app, w["call"])
    [land] = out["landings"]
    assert [s["task_id"] for s in land["steps"]] == [w["task"], w["code"]["card"]], land
    assert "'Add n'" in words and "'Add c'" in words and RM.PUSH_LINE in words, words
    before = git("rev-parse", "main", cwd=repo)

    # The stream lane: the card IS the preview, in every level; Deny merges nothing.
    for mode in ("always_ask", "auto", "yolo"):
        seen = chat_model(app, monkeypatch, w["call"])
        frames, order = await run_stream(app, mode, "deny")
        assert seen["tools"] and RM.MERGE in seen["tools"][0], mode
        assert len(order) == 1, (mode, order)
        frame = order[0]
        assert frame["tool"] == RM.MERGE and frame["once_only"] is True, mode
        assert frame["cost_note"] == words, (mode, frame["cost_note"])
        card = frame["start_card"]
        assert card["kind"] == "merge" and [x["id"] for x in card["landings"]] == [land["id"]], mode
        assert [s["task_id"] for s in card["landings"][0]["steps"]] == [w["task"], w["code"]["card"]]
        assert frame.get("can_always") is False, mode
        assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0, mode

    # The POST lane: never armed by the sentence (the ask tier); armed by
    # name, the same card in words and nothing merged.
    platform = app.state.platform
    real_router = platform.router

    class _PostModel:
        default_provider = "mock"

        def __init__(self) -> None:
            self.rounds: list[dict] = []

        async def complete(self, **kw):
            self.rounds.append({"tools": _names(kw.get("tools")), "messages": list(kw.get("messages") or [])})
            if len(self.rounds) == 1 and RM.MERGE in self.rounds[0]["tools"]:
                return RouteResult(LLMResponse(text="", tool_calls=[ToolCall(id="p0", name=RM.MERGE,
                                                                             arguments=dict(w["call"]))], usage={}),
                                   "mock", "mock")
            return RouteResult(LLMResponse(text="Done.", usage={}), "mock", "mock")

    try:
        model = _PostModel()
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": ASK}], auto_tools=True,
                                                   thread_id="chat_post"))
        assert RM.MERGE not in model.rounds[0]["tools"]
        model = _PostModel()
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": ASK}], tools=[RM.MERGE],
                                                   thread_id="chat_post"))
    finally:
        platform.router = real_router
    told = [m for m in model.rounds[1]["messages"] if getattr(m, "role", "") == "tool"]
    assert len(told) == 1
    content = str(told[0].content)
    assert content.startswith("NOT RUN: ") and words in content, content
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0

    # The yes: exactly the listed heads, merged; nothing pushed.
    chat_model(app, monkeypatch, w["call"])
    frames, order = await run_stream(app, "approve_for_me", "once")
    assert len(order) == 1 and order[0]["cost_note"] == words
    assert land_count(app) == 1, frames[-5:]
    for name in ("n.py", "c.py"):
        assert (repo / name).is_file(), name
    assert len(git("rev-list", "--first-parent", f"{before}..main", cwd=repo).split()) == 2
    assert git("remote", cwd=repo) == ""
    # The reply is told what the record says (the ledger's row).
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation

    with session_scope(platform.engine) as db:
        rows = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.tool == RM.MERGE)) if r.ok]
    assert len(rows) == 1 and "Nothing was pushed." in rows[0].output, [r.output for r in rows]
    assert "Undo puts main back" in rows[0].output, rows[0].output

    # The Undo from chat: its card says the plan; the yes puts main back.
    undo = app.state.platform.registry.get(RM.UNDO)
    ctx = _ctx(app, "chat_undo")
    merged_at = git("rev-parse", "main", cwd=repo)
    # No card shown first: nothing is undone.
    res = await undo.execute({}, ctx)
    assert not res.ok and res.error == RM.NO_UNDO_CARD, res
    assert git("rev-parse", "main", cwd=repo) == merged_at
    check = await undo.spend_check({}, ctx)
    assert check is not None and check.ask is True and check.once_only is True, check
    assert check.attended_only is True, check
    assert f"Undo puts main back at {before[:7]}" in check.words, check.words
    res = await undo.execute({}, ctx)
    assert res.ok, res.error
    assert git("rev-parse", "main", cwd=repo) == before
    # Nothing more to undo: no card, said in words.
    check = await undo.spend_check({}, ctx)
    assert check is not None and check.ask is False
    res = await undo.execute({}, ctx)
    assert not res.ok and res.error


async def test_a_head_that_moved_after_the_card_is_refused_and_no_card_merges_nothing(app, repo):
    w = await world(app, repo)
    tool = app.state.platform.registry.get(RM.MERGE)
    ctx = _ctx(app, "chat_moved")
    before = git("rev-parse", "main", cwd=repo)
    # No card shown first: nothing merges.
    res = await tool.execute(w["call"], ctx)
    assert not res.ok and res.error == RM.NO_CARD, res
    # The card, then the session's head moves: refused, nothing merged.
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True and check.card["kind"] == "merge"
    (w["code"]["wt"] / "c.py").write_bytes(b"C = 2\n")
    git("commit", "-q", "-am", "more", cwd=w["code"]["wt"])
    res = await tool.execute(w["call"], ctx)
    assert not res.ok and res.error.startswith("Nothing was merged: what would be merged changed"), res
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0
    # The card is used once: the same call again has no card.
    res = await tool.execute(w["call"], ctx)
    assert not res.ok and res.error == RM.NO_CARD
    assert land_count(app) == 0


async def test_a_merge_that_outlives_the_wait_says_it_is_still_merging_and_carries_on(app, repo, monkeypatch):
    """H-36 (25-c validator): chat's yes waits at most ``WAIT_S`` for its
    merge; one still running then says so in its own line (never a result it
    does not have), and it carries on by itself. The wait is cut to nothing
    and the merge held at its base move by an event, so the record is read
    while it runs: no sleep, no race."""
    import asyncio
    import threading

    from iron_jarvis.daemon.routes import night_land as NL

    w = await world(app, repo)
    tool = app.state.platform.registry.get(RM.MERGE)
    ctx = _ctx(app, "chat_long")
    before = git("rev-parse", "main", cwd=repo)
    gate = threading.Event()
    real_move = L.move_base

    def held_move(*a, **k):
        assert gate.wait(60), "the test never let the merge go on"
        return real_move(*a, **k)

    monkeypatch.setattr(L, "move_base", held_move)
    monkeypatch.setattr(RM, "WAIT_S", 0.0)
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True
    try:
        res = await tool.execute(w["call"], ctx)
    finally:
        gate.set()
    assert res.ok, res.error
    assert RM.STILL_MERGING.format(where=RM.where(NIGHT)) in res.output, res.output
    assert "Merged 2" not in res.output, res.output
    # It carries on by itself: the merge ends and main holds both branches.
    pending = [t for t in list(NL._TASKS) if t.get_name().startswith("ij-merge-all-")]  # noqa: SLF001
    if pending:
        await asyncio.wait(pending, timeout=120)
    assert len(git("rev-list", "--first-parent", f"{before}..main", cwd=repo).split()) == 2


async def test_the_reader_merges_nothing_and_says_the_list(app, repo):
    w = await world(app, repo)
    reader = app.state.platform.registry.get(RM.PREVIEW)
    before = git("rev-parse", "main", cwd=repo)
    res = await reader.execute(w["call"], _ctx(app, "chat_read"))
    assert res.ok, res.error
    assert "'Add n'" in res.output and "'Add c'" in res.output and RM.PUSH_LINE in res.output
    _said, out = await expected(app, w["call"])
    assert [x["local_only"] for x in out["landings"]] == [False], out["landings"]
    # "Last night" is the newest night with a summary, however old: which
    # night it is, is said first (review 4).
    assert res.output.splitlines()[0] == f"From the night of {M.night_label(NIGHT)}.", res.output
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0


def test_which_night_and_where_to_look_are_said_for_each_kind_of_merge():
    """A night's merge is looked at on Coding sessions › Last night; a merge
    of sessions' own branches only (no night: the board's key) in the
    session's Branch view, which is where its result and its Undo are. The
    card carries the night's heading for the screen."""
    assert RM.where(NIGHT) == "on " + RM.PLACE
    for none in ("", None, L.BOARD_NIGHT):
        assert RM.where(none) == "in " + RM.BRANCH_PLACE, none
    private = {"state": L.STOPPED, "merged": 0, "base": "main", "steps": [{"local_only": True}]}
    assert RM.result_line({**private, "night": L.BOARD_NIGHT}, hide=True) == (
        f"Nothing was merged into main: see why in {RM.BRANCH_PLACE}.")
    assert RM.result_line({**private, "night": NIGHT}, hide=True) == (
        f"Nothing was merged into main: see why on {RM.PLACE}.")
    assert RM.night_line(NIGHT) == f"From the night of {M.night_label(NIGHT)}."
    assert RM.night_line(L.BOARD_NIGHT) == "" == RM.night_line("")
    assert RM.preview_words({"night": NIGHT, "landings": []}).splitlines() == [RM.night_line(NIGHT),
                                                                                RM.NOTHING_TO_MERGE]
    assert RM.preview_words({"night": "", "landings": []}) == RM.NOTHING_TO_MERGE
    assert RM.card_of({"night": NIGHT, "landings": []})["night_label"] == M.night_label(NIGHT)
    assert RM.card_of({"night": "", "landings": []})["night_label"] == ""


async def local_only_world(app, repo: Path) -> dict:
    """:func:`world`, with the night task queued inside Local only work
    (H-1) and the Chat › Code session running Local only."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import night as N

    keep_command(app, repo)
    engine = app.state.platform.engine
    night = await code_branch(app, repo, {"n.py": "N = 1\n", "test_n.py": PASSING.format(n="n")}, "Add n")
    tid = night_task(app, repo, night, "Add n", position=1)
    with session_scope(engine) as db:
        t = db.get(N.NightTaskRecord, tid)
        t.local_only = True
        db.add(t)
        db.commit()
    summary(app, [tid])
    code = await code_branch(app, repo, {"c.py": "C = 1\n", "test_c.py": PASSING.format(n="c")}, "Add c")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, code["sid"])
        setup = json.loads(r.setup_json or "{}")
        setup["local_only"] = True
        r.setup_json = json.dumps(setup)
        db.add(r)
        db.commit()
    return {"night": night, "task": tid, "code": code, "call": {"night": "last", "cards": [code["card"]]}}


def _says_no_local_only_name(text: str, w: dict, repo: Path) -> None:
    for secret in ("Add n", "Add c", w["night"]["branch"], w["code"]["branch"], str(repo), repo.name):
        assert secret not in text, (secret, text)


async def test_local_only_work_is_named_only_as_one_in_a_turn_that_may_leave(app, repo):
    """H-1 / v1.399.0 ("Local only stays absolute"): in a turn that does not
    stay on this network, the reader, the card's words (the POST lane's NOT
    RUN), the yes's answer and the Undo card name a Local only task or
    session only as one — no title, branch or folder. The card on screen
    still shows them; a Local only turn hears them."""
    from iron_jarvis.providers.egress import local_only_scope

    w = await local_only_world(app, repo)
    reader = app.state.platform.registry.get(RM.PREVIEW)
    tool = app.state.platform.registry.get(RM.MERGE)
    ctx = _ctx(app, "chat_private")
    res = await reader.execute(w["call"], ctx)
    assert res.ok, res.error
    _says_no_local_only_name(res.output, w, repo)
    assert res.output.count(RM.LOCAL_ONLY_NAME) == 2, res.output
    assert RM.LOCAL_ONLY_SEE.format(where=RM.where(NIGHT)) in res.output, res.output
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True
    _says_no_local_only_name(check.words, w, repo)
    # The card on screen is the preview whole.
    titles = [s["title"] for land in check.card["landings"] for s in land["steps"]]
    assert sorted(titles) == ["Add c", "Add n"], titles
    with local_only_scope(True):
        heard = await reader.execute(w["call"], ctx)
    assert "'Add n'" in heard.output and "'Add c'" in heard.output, heard.output
    done = await tool.execute(w["call"], ctx)
    assert done.ok, done.error
    _says_no_local_only_name(done.output, w, repo)
    assert "Merged 2 into main." in done.output, done.output
    assert "folder" not in done.data["merges"][0]
    assert (repo / "n.py").is_file() and (repo / "c.py").is_file()
    undo = app.state.platform.registry.get(RM.UNDO)
    ucheck = await undo.spend_check({}, ctx)
    assert ucheck is not None and ucheck.ask is True
    _says_no_local_only_name(ucheck.words, w, repo)
    assert RM.LOCAL_ONLY_FOLDER in ucheck.words, ucheck.words


async def test_a_refusal_or_a_fault_of_local_only_work_names_none_of_it(app, repo, monkeypatch):
    """Review 4 of 25-c, closing the kind: EVERY answer of ``night_land`` and
    ``night_land_undo`` a model reads in a turn that may leave this network,
    a refusal included, names no Local only task, branch or folder — 25-a's
    refusals name a busy task by its title and a checkout by its folder. Each
    door: a Local only session busy at the yes (``merge_any.start``'s 409);
    an Undo refused by a checkout with changes (the plan's words, with no
    card and at the yes); an Undo refused because a session is busy
    (``night_land.undo``'s 409); a fault of each of the three tools. A Local
    only turn hears the refusal's own words, and a fault raises there."""
    from iron_jarvis.daemon.routes import build as BUILD
    from iron_jarvis.daemon.routes import night_land as NL
    from iron_jarvis.providers.egress import local_only_scope

    w = await local_only_world(app, repo)
    p = app.state.platform
    reader, tool, undo = (p.registry.get(n) for n in (RM.PREVIEW, RM.MERGE, RM.UNDO))
    ctx = _ctx(app, "chat_private_no")
    busy = w["code"]["sid"]
    before = git("rev-parse", "main", cwd=repo)

    async def merge_while_busy() -> str:
        check = await tool.spend_check(w["call"], ctx)
        assert check is not None and check.ask is True
        BUILD._STARTING.add(busy)  # noqa: SLF001 — the Local only session is still starting
        try:
            res = await tool.execute(w["call"], ctx)
        finally:
            BUILD._STARTING.discard(busy)  # noqa: SLF001
        assert not res.ok, res
        return res.error

    # 1. The merge's yes, refused because a Local only session is busy.
    said = await merge_while_busy()
    _says_no_local_only_name(said, w, repo)
    assert said == "Nothing was merged: " + RM.LOCAL_ONLY_NOT_STARTED.format(n="1 merge", where=RM.where(NIGHT))
    with local_only_scope(True):
        heard = await merge_while_busy()
    assert heard.startswith("Nothing was merged: 'Add c' is still answering"), heard
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0

    # The merge, for real.
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True
    done = await tool.execute(w["call"], ctx)
    assert done.ok, done.error
    merged = git("rev-parse", "main", cwd=repo)
    assert merged != before

    # 2. The Undo, refused at the yes because a Local only session is busy.
    async def undo_while_busy() -> str:
        ucheck = await undo.spend_check({}, ctx)
        assert ucheck is not None and ucheck.ask is True
        BUILD._STARTING.add(busy)  # noqa: SLF001
        try:
            res = await undo.execute({}, ctx)
        finally:
            BUILD._STARTING.discard(busy)  # noqa: SLF001
        assert not res.ok, res
        return res.error

    said = await undo_while_busy()
    _says_no_local_only_name(said, w, repo)
    assert said == RM.LOCAL_ONLY_NOT_UNDONE.format(where=RM.where(NIGHT)), said
    with local_only_scope(True):
        heard = await undo_while_busy()
    assert heard.startswith("'Add c' is still answering"), heard
    assert git("rev-parse", "main", cwd=repo) == merged

    # 3. The Undo, refused by a checkout of main with changes: no card, and
    # the refusal names the checkout's folder.
    (repo / "n.py").write_bytes(b"N = 2\n")
    try:
        ucheck = await undo.spend_check({}, ctx)
        assert ucheck is not None and ucheck.ask is False
        res = await undo.execute({}, ctx)
        assert not res.ok
        _says_no_local_only_name(res.error, w, repo)
        assert res.error == RM.LOCAL_ONLY_NOT_UNDONE.format(where=RM.where(NIGHT)), res.error
        with local_only_scope(True):
            heard = await undo.execute({}, ctx)
        assert "has changes that are not committed" in heard.error and repo.name in heard.error, heard.error
    finally:
        git("checkout", "--", "n.py", cwd=repo)
    assert git("rev-parse", "main", cwd=repo) == merged

    # 4. A fault of each tool: git's words or a path stay on this PC.
    async def look_fails(*_a, **_k):
        raise RuntimeError(f"git failed in {repo} on {w['code']['branch']}")

    def record_fails(*_a, **_k):
        raise RuntimeError(f"git failed in {repo}")

    monkeypatch.setattr(MA, "look_now", look_fails)
    monkeypatch.setattr(NL, "record_view", record_fails)
    fault = RM.LOCAL_ONLY_FAULT.format(kind="RuntimeError")
    for t, args in ((reader, w["call"]), (tool, w["call"]), (undo, {})):
        res = await t.execute(args, ctx)
        assert not res.ok and res.error == fault, (t.name, res)
        with local_only_scope(True), pytest.raises(RuntimeError):
            await t.execute(args, ctx)
    assert git("rev-parse", "main", cwd=repo) == merged


async def test_a_local_only_folder_that_cannot_be_read_is_named_only_as_one(app, repo, monkeypatch):
    """Review 5 of 25-c, closing the kind: a folder whose landing could not
    be read has no step, no row left out and no merge to carry the Local
    only mark, so the LANDING carries its work's mark itself
    (``landing._landings``, both of its fallbacks). Each door: the repository
    moved away (``GitRefused``, whose words name its path) and any other
    fault of the read (the landing's folder is its path). In a turn that may
    leave this network, the reader's answer and ``night_land``'s answer with
    no card (no card is shown) name neither; a Local only turn hears both."""
    from iron_jarvis.providers.egress import local_only_scope

    w = await local_only_world(app, repo)
    p = app.state.platform
    reader, tool = p.registry.get(RM.PREVIEW), p.registry.get(RM.MERGE)
    ctx = _ctx(app, "chat_private_unread")
    look = RM.where(NIGHT)
    # Every landing carries its work's mark, a folder that can be read too.
    _said, out = await expected(app, w["call"])
    assert [x["local_only"] for x in out["landings"]] == [True], out["landings"]

    async def said() -> list[str]:
        res = await reader.execute(w["call"], ctx)
        assert res.ok, res.error
        check = await tool.spend_check(w["call"], ctx)
        assert check is not None and check.ask is False, "a folder that cannot be read shows no card"
        done = await tool.execute(w["call"], ctx)
        assert not done.ok, done
        return [res.output, done.error]

    # 1. The repository moved away: git's refusal names its path.
    away = repo.parent / "moved-away"
    repo.rename(away)
    try:
        for text in await said():
            _says_no_local_only_name(text, w, repo)
            assert f"Into {RM.LOCAL_ONLY_FOLDER}:" in text, text
            assert f"It cannot merge now: see why {look}." in text, text
            assert RM.LOCAL_ONLY_SEE.format(where=look) in text, text
        with local_only_scope(True):
            heard = (await reader.execute(w["call"], ctx)).output
        assert f"The repository at {repo} is not there" in heard, heard
    finally:
        away.rename(repo)

    # 2. Any other fault of the read: the landing's folder is its path.
    def unreadable(*_a, **_k):
        raise OSError("the folder could not be read")

    monkeypatch.setattr(L, "_preview_group", unreadable)
    for text in await said():
        _says_no_local_only_name(text, w, repo)
        assert f"Into {RM.LOCAL_ONLY_FOLDER}:" in text, text
        assert f"It cannot merge now: see why {look}." in text, text
    with local_only_scope(True):
        heard = (await reader.execute(w["call"], ctx)).output
    assert f"Into {repo}:" in heard and "(OSError)" in heard, heard


def _restep(app, change) -> None:
    """Rewrite every merge record's steps through ``change(step)`` (None
    drops the step)."""
    import json

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope

    with session_scope(app.state.platform.engine) as db:
        for rec in db.exec(select(L.LandRecord)).all():
            steps = [change(dict(s)) for s in json.loads(rec.steps_json or "[]")]
            rec.steps_json = json.dumps([s for s in steps if s is not None])
            db.add(rec)
        db.commit()


async def test_an_undo_of_a_merge_whose_steps_say_nothing_reads_its_work(app, repo):
    """Review 5 of 25-c: a merge record whose steps do not say Local only
    (one made before this release: 25-a's Merge all and 24-b's board wrote
    no mark; a door that never looked: a False mark) is read by what its
    work says (``records_merge._read_record``): its night task queued inside
    Local only work, its Chat › Code session's setup Local only or not
    readable (H-17), or its task and session both gone (fail closed). Each,
    alone, keeps the Undo card's words and its refusal home in a turn that
    may leave this network. Work that is NOT Local only is still named: a
    Build › Code session's step, and the same steps once neither is."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import night as N

    w = await local_only_world(app, repo)
    p = app.state.platform
    tool, undo = p.registry.get(RM.MERGE), p.registry.get(RM.UNDO)
    ctx = _ctx(app, "chat_private_old")
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True
    done = await tool.execute(w["call"], ctx)
    assert done.ok, done.error
    night_sid, code_sid = w["night"]["sid"], w["code"]["sid"]

    async def words() -> str:
        ucheck = await undo.spend_check({}, ctx)
        assert ucheck is not None and ucheck.ask is True, ucheck
        return ucheck.words

    async def kept_home(why: str) -> None:
        said = await words()
        _says_no_local_only_name(said, w, repo)
        assert RM.LOCAL_ONLY_FOLDER in said, (why, said)

    def no_mark(s):
        s.pop("local_only", None)
        return s

    # No mark at all (a record made before this release), then a False one.
    _restep(app, no_mark)
    await kept_home("no mark")
    # Its refusal too: a checkout of main with changes names its folder.
    (repo / "n.py").write_bytes(b"N = 2\n")
    try:
        await undo.spend_check({}, ctx)
        res = await undo.execute({}, ctx)
        assert not res.ok and res.error == RM.LOCAL_ONLY_NOT_UNDONE.format(where=RM.where(NIGHT)), res
    finally:
        git("checkout", "--", "n.py", cwd=repo)
    _restep(app, lambda s: {**s, "local_only": False})
    await kept_home("a False mark")
    original = {}
    with session_scope(p.engine) as db:
        for rec in db.exec(__import__("sqlmodel").select(L.LandRecord)).all():
            original[rec.id] = rec.steps_json

    def only(thread: str):
        return lambda s: s if s.get("thread_id") == thread else None

    def put_back() -> None:
        with session_scope(p.engine) as db:
            for rid, steps in original.items():
                rec = db.get(L.LandRecord, rid)
                rec.steps_json = steps
                db.add(rec)
            db.commit()

    # Each source alone: the night task's own mark (its session is not
    # Local only), and the Chat › Code session's setup.
    _restep(app, only(night_sid))
    await kept_home("the night task's mark")
    put_back()
    _restep(app, only(code_sid))
    await kept_home("the session's setup")
    # A setup that cannot be read counts as Local only (H-17).
    with session_scope(p.engine) as db:
        r = db.get(ChatThreadRecord, code_sid)
        saved_setup = r.setup_json
        r.setup_json = "{not json"
        db.add(r)
        db.commit()
        db.refresh(r)
    with session_scope(p.engine) as db:
        t = db.get(N.NightTaskRecord, w["task"])
        t.local_only = False
        db.add(t)
        db.commit()
    put_back()
    await kept_home("an unreadable setup")
    # Its task and its session both gone: unsure, kept home.
    _restep(app, lambda s: {**s, "task_id": "gone_task", "thread_id": "gone_chat"})
    await kept_home("both gone")
    put_back()

    # Not Local only: named. The same steps once neither is Local only, and
    # a Build › Code session's step (no Local only switch).
    with session_scope(p.engine) as db:
        r = db.get(ChatThreadRecord, code_sid)
        setup = json.loads(saved_setup or "{}")
        setup["local_only"] = False
        r.setup_json = json.dumps(setup)
        db.add(r)
        db.commit()
    said = await words()
    assert f"into main in {repo}" in said and RM.LOCAL_ONLY_FOLDER not in said, said
    _restep(app, lambda s: {**s, "task_id": "tool:app_x", "thread_id": "app:app_x"})
    said = await words()
    assert f"into main in {repo}" in said and RM.LOCAL_ONLY_FOLDER not in said, said
    # A record read past the marking reader: a step with no mark counts.
    assert RM._record_private({"steps": [{"task_id": "x"}]}) is True  # noqa: SLF001
    assert RM._record_private({"steps": [{"task_id": "x", "local_only": False}]}) is False  # noqa: SLF001


async def test_the_boards_merge_of_a_local_only_session_marks_its_step(app, repo):
    """Review 5 of 25-c, the third door that writes a merge record: 24-b's
    board (``POST /board/coding/merge``) marks a Local only Chat › Code
    session's step, as chat's and the Branch view's do; chat's Undo of it
    then names none of it in a turn that may leave this network."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import board as BD
    from tests.test_board_coding_drop_v1 import board, branch_work, card_of
    from tests.test_board_coding_drop_v1 import finished as board_finished
    from tests.test_build_sessions_v1367 import asgi

    keep_command(app, repo)
    s = await branch_work(app, repo, {"a.py": "A = 1\n", "test_a.py": PASSING.format(n="a")}, "Add a",
                          check="passed")
    engine = app.state.platform.engine
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, s["sid"])
        setup = json.loads(r.setup_json or "{}")
        setup["local_only"] = True
        r.setup_json = json.dumps(setup)
        db.add(r)
        db.commit()
    BD.forget_cache()
    card = card_of(await board(app), s["card"])
    assert card["lane"] == BD.READY and card["merge"] is True, card
    status, look = await asgi(app, "GET", f"/board/coding/merge?card={s['card']}")
    assert status == 200, look
    [step] = look["landing"]["steps"]
    assert step["local_only"] is True and look["landing"]["local_only"] is True, look["landing"]
    status, started = await asgi(app, "POST", "/board/coding/merge",
                                 {"card": s["card"], "preview_id": look["landing"]["id"]})
    assert status == 202, started
    rec = await board_finished(app, started["merge"]["id"])
    assert rec["state"] == L.MERGED, rec
    [kept] = [x for x in L.records_for_night(engine, L.BOARD_NIGHT)]
    assert [st.get("local_only") for st in json.loads(kept.steps_json)] == [True]
    ucheck = await app.state.platform.registry.get(RM.UNDO).spend_check({}, _ctx(app, "chat_private_board"))
    assert ucheck is not None and ucheck.ask is True
    assert str(repo) not in ucheck.words and "Add a" not in ucheck.words, ucheck.words
    assert RM.LOCAL_ONLY_FOLDER in ucheck.words, ucheck.words


# --------------------------------------------------------------------------- #
# the board's reader a merge turn arms: Local only work named only as one
# --------------------------------------------------------------------------- #

#: A merge that names a session: it arms ``coding_board`` (and the merge).
BOARD_ASK = "merge my coding session's branch into main"


async def board_world(app, repo: Path, tmp_path: Path) -> dict:
    """On the board: a Local only Chat › Code session on its own branch in
    its own folder ("garden"), Ready to review and mergeable; a Local only
    night task queued in that folder; and an ordinary session in ``repo``
    ("shop"), Ready to review and mergeable."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import board as BD
    from iron_jarvis.harness import night as N
    from tests.test_board_coding_drop_v1 import board, branch_work, card_of

    garden = make_repo(tmp_path / "garden")
    plain = await branch_work(app, repo, {"b.py": "B = 1\n"}, "Add b", check="passed")
    private = await branch_work(app, garden, {"a.py": "A = 1\n"}, "Add a", check="passed")
    engine = app.state.platform.engine
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, private["sid"])
        setup = json.loads(r.setup_json or "{}")
        setup["local_only"] = True
        r.setup_json = json.dumps(setup)
        db.add(r)
        db.commit()
    task = N.add_task(engine, folder=str(garden), words="Tidy the notes", local_only=True)
    BD.forget_cache()
    cards = await board(app)
    for s in (plain, private):
        card = card_of(cards, s["card"])
        assert card["lane"] == BD.READY and card["merge"] is True and card["tonight"] is True, card
    # The Board page (GET /board/coding) shows the Local only card whole.
    shown = card_of(cards, private["card"])
    assert shown["local_only"] is True and shown["title"] == "Add a" and shown["folder_name"] == "garden", shown
    assert shown["branch"] == private["branch"], shown
    assert card_of(cards, plain["card"])["local_only"] is False
    assert card_of(cards, f"night:{task['id']}")["local_only"] is True
    return {"plain": plain, "private": private, "garden": garden, "task": task["id"],
            "secrets": ("Add a", private["branch"], "Tidy the notes", str(garden), garden.name)}


def _heard(messages: list) -> str:
    """What the model was told by its tools in one round (the tool messages)."""
    said = []
    for m in messages:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
        if role == "tool":
            said.append(str(m.get("content") if isinstance(m, dict) else getattr(m, "content", "")))
    assert said, "no tool result reached the model"
    return "\n".join(said)


def _says_the_board_named_local_only_work_as_one(said: str, w: dict) -> None:
    for secret in w["secrets"]:
        assert secret not in said, (secret, said)
    private, task = w["private"]["card"], f"night:{w['task']}"
    # Each line that names a card: the lane listings, Tonight's, and the
    # cards that can be merged (25-c's new line).
    assert "Ready to review: " in said and f"A Local only task (card {private}): Its tests passed" in said, said
    assert f"A Local only task (card {task}): Queued for tonight" in said, said
    assert "Can go on Tonight's list: " in said and f"A Local only task is card {private}" in said, said
    merged_line = said[said.index("Can be merged: "):]
    assert f"A Local only task is card {private}" in merged_line, said
    assert BD.LOCAL_ONLY_SEE in said, said
    # Anti-vacuity: the ordinary session is named by its title and folder.
    assert '"Add b" (shop)' in said and f'"Add b" is card {w["plain"]["card"]}' in merged_line, said


def board_model(app, monkeypatch) -> dict[str, Any]:
    """The chat's own model (the stream lane): while ``coding_board`` is
    armed, round one calls it; later rounds say "Done."."""
    router = app.state.platform.router
    seen: dict[str, Any] = {"rounds": 0, "tools": [], "messages": []}

    async def stream(**kw):
        names = _names(kw.get("tools"))
        seen["tools"].append(names)
        seen["messages"].append(list(kw.get("messages") or []))
        i = seen["rounds"]
        seen["rounds"] += 1
        if i == 0 and RM.BOARD in names:
            resp = LLMResponse(text="", tool_calls=[ToolCall(id="b0", name=RM.BOARD, arguments={})])
        else:
            resp = LLMResponse(text="Done.")
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    monkeypatch.setattr(router, "stream", stream)
    return seen


class _BoardPostModel:
    """The chat's own model (the POST lane): round one calls ``coding_board``
    while it is armed."""

    default_provider = "mock"

    def __init__(self) -> None:
        self.rounds: list[dict] = []

    async def complete(self, **kw):
        self.rounds.append({"tools": _names(kw.get("tools")), "messages": list(kw.get("messages") or [])})
        if len(self.rounds) == 1 and RM.BOARD in self.rounds[0]["tools"]:
            return RouteResult(LLMResponse(text="", tool_calls=[ToolCall(id="p0", name=RM.BOARD, arguments={})],
                                           usage={}), "mock", "mock")
        return RouteResult(LLMResponse(text="Done.", usage={}), "mock", "mock")


async def post_board_turn(app, **body) -> list[dict]:
    platform = app.state.platform
    real_router = platform.router
    model = _BoardPostModel()
    try:
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": BOARD_ASK}],
                                                   auto_tools=True, **body))
    finally:
        platform.router = real_router
    assert RM.BOARD in model.rounds[0]["tools"], model.rounds[0]["tools"]
    assert len(model.rounds) >= 2, model.rounds
    return model.rounds


async def test_the_boards_reader_names_local_only_work_only_as_one_in_both_lanes(app, repo, tmp_path,
                                                                                    monkeypatch):
    """Review 5 of 25-c (fix b, widened): a merge that names a session arms
    ``coding_board`` (``merge_tools_for``), whose words name each card that
    can be merged. In a turn that may not hear Local only work, the reader
    names a Local only session or night task only as "A Local only task"
    with its card's id, in EVERY line (the lanes, Tonight's, "Can be merged")
    and in its data, as night_land_preview does. Through BOTH chat lanes."""
    w = await board_world(app, repo, tmp_path)
    # The stream lane.
    seen = board_model(app, monkeypatch)
    body = {"messages": [{"role": "user", "content": BOARD_ASK}], "auto_tools": True, "approval_mode": "auto",
            "turn_id": "turn-board-private", "mcp_cards": True}
    await _drive_stream(app, body)
    assert seen["tools"] and RM.BOARD in seen["tools"][0] and RM.MERGE in seen["tools"][0], seen["tools"]
    assert seen["rounds"] >= 2, seen
    _says_the_board_named_local_only_work_as_one(_heard(seen["messages"][1]), w)
    # The POST lane.
    rounds = await post_board_turn(app, thread_id="chat_board_post")
    _says_the_board_named_local_only_work_as_one(_heard(rounds[1]["messages"]), w)
    # Its data: the cards' fields carry no title, folder or branch of it.
    import json

    res = await app.state.platform.registry.get(RM.BOARD).execute({}, _ctx(app, "chat_board_data"))
    assert res.ok, res.error
    kept = json.dumps(res.data)
    for secret in w["secrets"]:
        assert secret not in kept, (secret, kept)
    by_id = {c["id"]: c for c in res.data["cards"]}
    private = by_id[w["private"]["card"]]
    assert private["title"] == RM.LOCAL_ONLY_NAME and private["folder"] == "" and private["local_only"] is True
    assert by_id[w["plain"]["card"]]["title"] == "Add b" and "local_only" not in by_id[w["plain"]["card"]]


async def test_a_local_only_chat_still_hears_the_boards_names(app, repo, tmp_path):
    """A chat that is Local only itself (its turn stays on this network)
    hears the board whole: the Local only session's title and folder, in its
    words and its data."""
    from iron_jarvis.providers.egress import local_only_scope

    w = await board_world(app, repo, tmp_path)
    rounds = await post_board_turn(app, thread_id="chat_board_local", local_only=True)
    heard = _heard(rounds[1]["messages"])
    assert '"Add a" (garden): Its tests passed' in heard, heard
    assert f'"Add a" is card {w["private"]["card"]}' in heard[heard.index("Can be merged: "):], heard
    assert '"Tidy the notes" (garden)' in heard and RM.LOCAL_ONLY_NAME not in heard, heard
    with local_only_scope(True):
        res = await app.state.platform.registry.get(RM.BOARD).execute({}, _ctx(app, "chat_board_local"))
    by_id = {c["id"]: c for c in res.data["cards"]}
    assert by_id[w["private"]["card"]]["title"] == "Add a" and by_id[w["private"]["card"]]["folder"] == str(
        w["garden"]), by_id


async def test_tonights_list_names_local_only_work_only_as_one(app, repo, tmp_path):
    """The same kind, the other reader a merge turn can arm ("merge last
    night's work and show tonight's list" arms ``night_task_list``): a task
    queued inside Local only work is named only as one, with its id; a Local
    only turn hears its words and folder."""
    from iron_jarvis.harness import night as N
    from iron_jarvis.providers.egress import local_only_scope

    assert "night_task_list" in REC.record_tools_for("merge last night's work and show tonight's list")
    garden = make_repo(tmp_path / "garden")
    engine = app.state.platform.engine
    private = N.add_task(engine, folder=str(garden), words="Tidy the notes", local_only=True)
    N.add_task(engine, folder=str(repo), words="Update the changelog")
    reader = app.state.platform.registry.get("night_task_list")
    res = await reader.execute({}, _ctx(app, "chat_tonight"))
    assert res.ok, res.error
    for secret in ("Tidy the notes", str(garden), garden.name):
        assert secret not in res.output, (secret, res.output)
    assert f"{RM.LOCAL_ONLY_NAME} — queued (id {private['id']})" in res.output, res.output
    assert "“Update the changelog” — queued, in " in res.output, res.output
    with local_only_scope(True):
        heard = await reader.execute({}, _ctx(app, "chat_tonight"))
    assert "“Tidy the notes” — queued, in " in heard.output and str(garden) in heard.output, heard.output


# --------------------------------------------------------------------------- #
# review 9: work put on Tonight's list from a Local only session's card
# --------------------------------------------------------------------------- #

#: A merge that names a session AND asks for Tonight's list: it arms both
#: readers (``coding_board`` and ``night_task_list``).
TONIGHT_ASK = "merge my coding session's branch into main and show tonight's list"
READERS_CALLED = [(RM.BOARD, {}), ("night_task_list", {})]


def readers_model(app, monkeypatch, calls: list) -> dict[str, Any]:
    """The chat's own model (the stream lane): round one calls each tool of
    ``calls`` that is armed; later rounds say "Done."."""
    router = app.state.platform.router
    seen: dict[str, Any] = {"rounds": 0, "tools": [], "messages": []}

    async def stream(**kw):
        names = _names(kw.get("tools"))
        seen["tools"].append(names)
        seen["messages"].append(list(kw.get("messages") or []))
        i = seen["rounds"]
        seen["rounds"] += 1
        wanted = [ToolCall(id=f"r{n}", name=name, arguments=dict(args))
                  for n, (name, args) in enumerate(calls) if name in names]
        resp = LLMResponse(text="", tool_calls=wanted) if i == 0 and wanted else LLMResponse(text="Done.")
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    monkeypatch.setattr(router, "stream", stream)
    return seen


class _ReadersPostModel:
    """The chat's own model (the POST lane): round one calls each tool of
    ``calls`` that is armed."""

    default_provider = "mock"

    def __init__(self, calls: list) -> None:
        self.calls = calls
        self.rounds: list[dict] = []

    async def complete(self, **kw):
        names = _names(kw.get("tools"))
        self.rounds.append({"tools": names, "messages": list(kw.get("messages") or [])})
        wanted = [ToolCall(id=f"p{n}", name=name, arguments=dict(args))
                  for n, (name, args) in enumerate(self.calls) if name in names]
        if len(self.rounds) == 1 and wanted:
            return RouteResult(LLMResponse(text="", tool_calls=wanted, usage={}), "mock", "mock")
        return RouteResult(LLMResponse(text="Done.", usage={}), "mock", "mock")


async def heard_in_both_lanes(app, monkeypatch, ask: str, calls: list, thread: str, *,
                              local_only: bool = False) -> list[str]:
    """What the model was told by ``calls`` through the stream lane (not for
    a Local only chat) and the POST lane, each tool armed by ``ask``."""
    said: list[str] = []
    if not local_only:
        seen = readers_model(app, monkeypatch, calls)
        body = {"messages": [{"role": "user", "content": ask}], "auto_tools": True, "approval_mode": "auto",
                "turn_id": f"turn-{thread}", "mcp_cards": True}
        await _drive_stream(app, body)
        assert seen["rounds"] >= 2 and all(n in seen["tools"][0] for n, _ in calls), seen["tools"]
        said.append(_heard(seen["messages"][1]))
    platform = app.state.platform
    real_router = platform.router
    model = _ReadersPostModel(calls)
    try:
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": ask}], auto_tools=True,
                                                   thread_id=thread, **({"local_only": True} if local_only else {})))
    finally:
        platform.router = real_router
    assert all(n in model.rounds[0]["tools"] for n, _ in calls), model.rounds[0]["tools"]
    assert len(model.rounds) >= 2, model.rounds
    said.append(_heard(model.rounds[1]["messages"]))
    return said


async def from_card_world(app, repo: Path, tmp_path: Path) -> dict:
    """Review 9 of 25-c: work put on Tonight's list from board cards through
    the REAL ``POST /build/night`` (24-b): a Local only Chat › Code session
    on its own branch in "garden" (its task carries it on), a Local only one
    working in "orchard" directly (no branch of its own: its task starts a
    new session from its hand-off, linked to it only by its card), and an
    ordinary session's card in "shop"."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from tests.test_board_coding_drop_v1 import branch_work
    from tests.test_build_git_v1375 import new_branch_session
    from tests.test_build_sessions_v1367 import asgi

    garden, orchard = make_repo(tmp_path / "garden"), make_repo(tmp_path / "orchard")
    kept = await branch_work(app, garden, {"a.py": "A = 1\n"}, "Paint the shed", check="failed")
    direct = (await new_branch_session(app, orchard, branch=False))["id"]
    plain = await branch_work(app, repo, {"b.py": "B = 1\n"}, "Add b", check="failed")
    engine = app.state.platform.engine
    with session_scope(engine) as db:
        for sid in (kept["sid"], direct):
            r = db.get(ChatThreadRecord, sid)
            setup = json.loads(r.setup_json or "{}")
            setup["local_only"] = True
            r.setup_json = json.dumps(setup)
            if sid == direct:
                r.title = "Plant the bulbs"
            db.add(r)
        db.commit()
    tasks: dict[str, dict] = {}
    for name, sid in (("kept", kept["sid"]), ("direct", direct), ("plain", plain["sid"])):
        status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": sid}})
        assert status == 201, (name, task)
        tasks[name] = task
    assert tasks["kept"]["continue_thread"] == kept["sid"], tasks["kept"]
    assert tasks["direct"]["continue_thread"] == "" and tasks["direct"]["from_card"] == f"code:{direct}"
    assert tasks["direct"]["words"] == "Carry on with: Plant the bulbs", tasks["direct"]
    return {"kept": kept, "direct": direct, "plain": plain, "tasks": tasks, "garden": garden, "orchard": orchard,
            "secrets": ("Paint the shed", "Plant the bulbs", kept["branch"], str(garden), garden.name,
                        str(orchard), orchard.name)}


def _says_tonights_local_only_work_as_one(said: str, w: dict) -> None:
    for secret in w["secrets"]:
        assert secret not in said, (secret, said)
    t = w["tasks"]
    # The board: the session carried on is its own card; the new session's
    # task is a night card of its own.
    assert f"A Local only task (card {w['kept']['card']}): Queued for tonight" in said, said
    assert f"A Local only task (card night:{t['direct']['id']}): Queued for tonight" in said, said
    assert BD.LOCAL_ONLY_SEE in said, said
    # Tonight's list: each by its id only.
    for name in ("kept", "direct"):
        assert f"{RM.LOCAL_ONLY_NAME} — queued (id {t[name]['id']})" in said, (name, said)
    assert "Names of Local only work stay on this PC: they are on Coding sessions › Tonight." in said, said
    # Anti-vacuity: the ordinary card is named by its title and folder.
    assert '"Add b" (shop): Queued for tonight' in said, said
    assert "“Carry on with: Add b” — queued, in " in said, said


async def test_work_queued_from_a_local_only_sessions_card_is_local_only_and_named_only_as_one(
        app, repo, tmp_path, monkeypatch):
    """Review 9 of 25-c (H-1), closing the kind at both ends. (a) Work put on
    Tonight's list from a Local only session's card through the real
    ``POST /build/night`` carries the Local only mark, both kinds (it
    carries the session on; it starts a new session from its hand-off), so
    that session runs Local only (``night_setup``); an ordinary card's does
    not. (b) A task queued BEFORE it carried the mark (its own mark False)
    is still read by the session it names (``board.local_only_tasks``). In
    a turn that may not hear Local only work, ``coding_board`` (its words
    and its data) and ``night_task_list`` name it only as one, through BOTH
    chat lanes, in both states."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.daemon.routes.night import night_setup
    from iron_jarvis.harness import night as N

    w = await from_card_world(app, repo, tmp_path)
    engine = app.state.platform.engine
    t = w["tasks"]
    # (a) the mark, on each kind; and the session the new task starts.
    assert t["kept"]["local_only"] is True and t["direct"]["local_only"] is True, t
    assert t["plain"]["local_only"] is False, t["plain"]
    assert night_setup(N.get_task(engine, t["direct"]["id"])).get("local_only") is True
    assert night_setup(N.get_task(engine, t["plain"]["id"])).get("local_only") is None

    async def check(state: str) -> None:
        BD.forget_cache()
        for said in await heard_in_both_lanes(app, monkeypatch, TONIGHT_ASK, READERS_CALLED, f"chat_tonight_{state}"):
            _says_tonights_local_only_work_as_one(said, w)
        BD.forget_cache()
        res = await app.state.platform.registry.get(RM.BOARD).execute({}, _ctx(app, f"chat_board_{state}"))
        assert res.ok, res.error
        kept = json.dumps(res.data)
        for secret in w["secrets"]:
            assert secret not in kept, (state, secret, kept)
        by_id = {c["id"]: c for c in res.data["cards"]}
        night_card = by_id[f"night:{t['direct']['id']}"]
        assert night_card["title"] == RM.LOCAL_ONLY_NAME and night_card["folder"] == "", night_card
        assert by_id[w["plain"]["card"]]["title"] == "Add b", by_id

    await check("marked")
    # (b) The same tasks as queued before this release: no mark of their own.
    with session_scope(engine) as db:
        for task in t.values():
            rec = db.get(N.NightTaskRecord, task["id"])
            rec.local_only = False
            db.add(rec)
        db.commit()
    assert not any(N.get_task(engine, task["id"])["local_only"] for task in t.values())
    await check("unmarked")


async def test_a_local_only_chat_still_hears_tonights_work_from_a_local_only_card(
        app, repo, tmp_path, monkeypatch):
    """A chat that is Local only itself hears work queued from a Local only
    session's card whole: its words and its folder, in Tonight's list and on
    the board (words and data)."""
    from iron_jarvis.providers.egress import local_only_scope

    w = await from_card_world(app, repo, tmp_path)
    t = w["tasks"]
    [heard] = await heard_in_both_lanes(app, monkeypatch, TONIGHT_ASK, READERS_CALLED, "chat_tonight_local",
                                        local_only=True)
    assert "“Carry on with: Plant the bulbs” — queued, in " in heard and str(w["orchard"]) in heard, heard
    assert "“Carry on with: Paint the shed” — queued, in " in heard, heard
    assert '"Carry on with: Plant the bulbs" (orchard): Queued for tonight' in heard, heard
    assert '"Paint the shed" (garden): Queued for tonight' in heard, heard
    assert RM.LOCAL_ONLY_NAME not in heard, heard
    BD.forget_cache()
    with local_only_scope(True):
        res = await app.state.platform.registry.get(RM.BOARD).execute({}, _ctx(app, "chat_board_local9"))
    night_card = {c["id"]: c for c in res.data["cards"]}[f"night:{t['direct']['id']}"]
    assert night_card["title"] == "Carry on with: Plant the bulbs", night_card
    assert night_card["folder"] == str(w["orchard"]), night_card


async def test_work_queued_again_or_started_from_a_local_only_card_stays_local_only(
        app, repo, tmp_path, monkeypatch):
    """Review 9 of 25-c (the reviewer's note on 24-b's hand-off): a task
    queued from a Local only session's card BEFORE it carried the mark runs
    Local only all the same when it starts (``start_task`` reads the session
    it names), so the session's hand-off never reaches a model off this PC;
    and a task put on Tonight's list again from such a task's card (``from``
    a night card) carries the mark."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.daemon.routes import build as build_routes
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night as N
    from tests.test_build_sessions_v1367 import asgi, setup_of

    w = await from_card_world(app, repo, tmp_path)
    engine = app.state.platform.engine
    first = w["tasks"]["direct"]["id"]
    with session_scope(engine) as db:
        rec = db.get(N.NightTaskRecord, first)
        rec.local_only, rec.state = False, N.FAILED
        db.add(rec)
        db.commit()
    # Again, from the night card of a task that has no mark of its own.
    status, again = await asgi(app, "POST", "/build/night", {"from": {"kind": "night", "id": first}})
    assert status == 201, again
    assert again["from_card"] == f"night:{first}" and again["local_only"] is True, again
    # Queued before it carried the mark: it starts Local only all the same.
    with session_scope(engine) as db:
        rec = db.get(N.NightTaskRecord, again["id"])
        rec.local_only = False
        db.add(rec)
        db.commit()
    seen: list[str] = []

    async def fake_turn(d, thread, text, turn_id, *, started_by="", model_note="", **kw):
        seen.append(thread)

    monkeypatch.setattr(build_routes, "start_build_turn", fake_turn)
    monkeypatch.setattr(night_routes, "pay_problem", lambda platform, provider, model: "")
    started = await night_routes.start_task(app.state.d, N.get_task(engine, again["id"]))
    got = N.get_task(engine, again["id"])
    assert started is True, (got["state"], got.get("notes"))
    assert got["thread_id"] and seen == [got["thread_id"]], (seen, got)
    assert setup_of(app, got["thread_id"]).get("local_only") is True
    # An ordinary card's task starts as it did.
    plain = w["tasks"]["plain"]
    assert plain["local_only"] is False


def test_which_night_tasks_hold_local_only_work_reads_every_session_they_name(app, monkeypatch):
    """Review 9 of 25-c: ``board.local_only_tasks`` counts a task by its own
    mark, its morning's, or ANY Chat › Code session it names, read from the
    records: its own (``thread_id``), the one it carries on
    (``continue_thread``), the one whose card it came from (``from_card``
    "code:<id>"), Local only or with a setup that cannot be read (H-17); a
    task queued again holds what the one it came from held, listed or not;
    a session that is gone, a Build › Code card and an ordinary session say
    nothing; a read that fails counts every task. Review 11: a session holds
    what a night task that ran in it holds (``local_only_sessions``)."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import night as N

    engine = app.state.platform.engine
    with session_scope(engine) as db:
        for sid, raw in (("chat_lo", json.dumps({"local_only": True})), ("chat_bad", "{not json"),
                         ("chat_plain", json.dumps({"local_only": False}))):
            db.add(ChatThreadRecord(id=sid, title=sid, setup_json=raw))
        db.commit()
    tasks = [
        {"id": "own", "local_only": True},
        {"id": "morning", "morning": {"local_only": True}},
        {"id": "thread", "thread_id": "chat_lo"},
        {"id": "carry", "continue_thread": "chat_lo"},
        {"id": "card", "from_card": "code:chat_lo"},
        {"id": "unread", "from_card": "code:chat_bad"},
        {"id": "again", "from_card": "night:card"},
        {"id": "plain", "thread_id": "chat_plain", "from_card": "code:chat_plain"},
        {"id": "gone", "from_card": "code:chat_gone"},
        {"id": "tool", "from_card": "tool:chat_lo"},
        {"id": "loop", "from_card": "night:loop"},
    ]
    assert BD.local_only_tasks(engine, tasks) == {"own", "morning", "thread", "carry", "card", "unread", "again"}
    # A task queued again from one that is not listed is read from the records.
    old = N.add_task(engine, folder=str(Path(app.state.platform.config.home)), words="Water the ferns",
                     from_card="code:chat_lo")
    assert BD.local_only_tasks(engine, [{"id": "later", "from_card": f"night:{old['id']}"}]) == {"later"}
    # Review 11 of 25-c, THE one judgement (``board.local_only_held``): a
    # session holds what a night task that ran in it (``thread_id``) or
    # carries it on (``continue_thread``) holds. So does a task queued from
    # that session's card before it carried the mark, and a session where
    # that one ran, one link further. An ordinary session where an ordinary
    # task ran holds nothing.
    with session_scope(engine) as db:
        for sid in ("chat_ran", "chat_carried", "chat_next", "chat_calm"):
            db.add(ChatThreadRecord(id=sid, title=sid, setup_json=json.dumps({})))
        db.add(ChatThreadRecord(id="chat_origin", title="chat_origin", setup_json=json.dumps({"local_only": True})))
        db.commit()
    folder = str(Path(app.state.platform.config.home))
    ran = N.add_task(engine, folder=folder, words="Plant the bulbs", from_card="code:chat_origin")
    N.set_session(engine, ran["id"], thread_id="chat_ran")
    N.add_task(engine, folder=folder, words="Carry on", continue_thread="chat_carried", local_only=True)
    after = N.add_task(engine, folder=folder, words="Carry on with: Plant the bulbs", from_card="code:chat_ran")
    N.set_session(engine, after["id"], thread_id="chat_next")
    calm = N.add_task(engine, folder=folder, words="Rake the leaves", from_card="code:chat_plain")
    N.set_session(engine, calm["id"], thread_id="chat_calm")
    asked = ["chat_ran", "chat_carried", "chat_next", "chat_calm", "chat_plain", "chat_lo", "chat_bad", "chat_gone"]
    assert BD.local_only_sessions(engine, asked) == {"chat_ran", "chat_carried", "chat_next", "chat_lo", "chat_bad"}
    assert BD.local_only_tasks(engine, [{"id": "from_ran", "from_card": "code:chat_ran"},
                                        {"id": "on_ran", "continue_thread": "chat_ran"},
                                        {"id": "on_calm", "continue_thread": "chat_calm"}]) == {"from_ran", "on_ran"}
    assert BD.local_only_held(engine, ["chat_next"], [{"id": "x", "thread_id": "chat_calm"}]) == ({"chat_next"}, set())
    # Fail closed: the records cannot be read.
    from iron_jarvis.harness import board as board_mod

    def broken(_engine):
        raise RuntimeError("the database is locked")

    monkeypatch.setattr(board_mod, "session_scope", broken)
    assert BD.local_only_tasks(engine, [{"id": "plain", "thread_id": "chat_plain"}]) == {"plain"}
    assert BD.local_only_sessions(engine, ["chat_plain"]) == {"chat_plain"}


async def test_a_nights_work_from_a_local_only_card_is_kept_home_in_the_merge_and_on_the_phone(
        app, repo, monkeypatch):
    """Review 9 of 25-c, the same kind in the merge's own readers: a night
    task queued from a Local only session's card before it carried the mark
    ran in a session of its own that is NOT Local only, so its summary row
    says nothing. In a turn that may leave this PC, chat's preview (both
    lanes), the merge's card words and the Undo card (its steps' marks
    cleared, as a record made before this release) name it only as one; the
    phone's morning message carries none of it."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.events import EventType
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.daemon.routes import night as NR
    from iron_jarvis.harness import night as N

    keep_command(app, repo)
    engine = app.state.platform.engine
    origin = await code_branch(app, repo, {"o.py": "O = 1\n"}, "Plant the bulbs")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, origin["sid"])
        r.setup_json = json.dumps({**json.loads(r.setup_json or "{}"), "local_only": True})
        db.add(r)
        db.commit()
    night = await code_branch(app, repo, {"n.py": "N = 1\n", "test_n.py": PASSING.format(n="n")},
                              "Carry on with: Plant the bulbs")
    tid = night_task(app, repo, night, "Carry on with: Plant the bulbs", position=1)
    with session_scope(engine) as db:
        rec = db.get(N.NightTaskRecord, tid)
        rec.from_card = origin["card"]
        db.add(rec)
        db.commit()
    summary(app, [tid])
    assert M.get_summary(engine, NIGHT)["rows"][0]["local_only"] is False
    secrets = ("Plant the bulbs", night["branch"], origin["branch"], str(repo), repo.name)

    def home(said: str) -> None:
        for secret in secrets:
            assert secret not in said, (secret, said)

    call = {"night": "last"}
    for said in await heard_in_both_lanes(app, monkeypatch, "What would be merged from last night?",
                                          [(RM.PREVIEW, call)], "chat_night_card"):
        home(said)
        assert RM.LOCAL_ONLY_NAME in said, said
    p = app.state.platform
    ctx = _ctx(app, "chat_night_card")
    check = await p.registry.get(RM.MERGE).spend_check(call, ctx)
    assert check is not None and check.ask is True
    home(check.words)
    # The card on the screen shows it whole.
    assert [s["title"] for land in check.card["landings"] for s in land["steps"]] == [
        "Carry on with: Plant the bulbs"]
    done = await p.registry.get(RM.MERGE).execute(call, ctx)
    assert done.ok, done.error
    home(done.output)
    _restep(app, lambda s: {**s, "local_only": False})
    ucheck = await p.registry.get(RM.UNDO).spend_check({}, ctx)
    assert ucheck is not None and ucheck.ask is True
    home(ucheck.words)
    assert RM.LOCAL_ONLY_FOLDER in ucheck.words, ucheck.words
    # The phone's morning message.
    sent: list[dict] = []
    real = p.event_bus.publish

    async def publish(kind, payload, **kw):
        if kind == EventType.BUILD_NIGHT_SUMMARY:
            sent.append(payload)
        return await real(kind, payload, **kw)

    monkeypatch.setattr(p.event_bus, "publish", publish)
    assert await NR._announce_once(p, NIGHT) is True  # noqa: SLF001
    [payload] = sent
    home(M.phone_message(payload))


async def test_a_session_that_ran_a_local_only_cards_night_task_is_named_only_as_one(
        app, repo, tmp_path, monkeypatch):
    """Review 10 of 25-c (the code card's half of ``board.cards``): a night
    task queued from a Local only session's card before it carried the mark
    RAN in a session of its own that is not Local only (its ``thread_id``),
    so that session's card is the task's card. ``coding_board`` names it
    only as one, through BOTH chat lanes and in its data, because its task
    names the Local only session it came from (``board.local_only_tasks``),
    not by the task's own mark."""
    import json
    from datetime import datetime, timedelta, timezone

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import night as N
    from tests.test_board_coding_drop_v1 import branch_work

    engine = app.state.platform.engine
    garden, barn = make_repo(tmp_path / "garden"), make_repo(tmp_path / "barn")
    origin = await branch_work(app, garden, {"o.py": "O = 1\n"}, "Plant the bulbs", check="failed")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, origin["sid"])
        r.setup_json = json.dumps({**json.loads(r.setup_json or "{}"), "local_only": True})
        db.add(r)
        db.commit()
    ran = await branch_work(app, repo, {"n.py": "N = 1\n"}, "Carry on with: Plant the bulbs", check="passed")
    plain = await branch_work(app, barn, {"b.py": "B = 1\n"}, "Add b", check="passed")
    ended = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    with session_scope(engine) as db:
        rec = N.NightTaskRecord(folder=str(repo), words="Carry on with: Plant the bulbs", position=1, state="done",
                                thread_id=ran["sid"], branch=ran["branch"], night=NIGHT, from_card=origin["card"],
                                started_at=ended - timedelta(minutes=5), ended_at=ended)
        db.add(rec)
        db.commit()
        tid = rec.id
    task = N.get_task(engine, tid)
    assert task["local_only"] is False and task["thread_id"] == ran["sid"], task
    assert BD.local_only_tasks(engine, [task]) == {tid}
    secrets = ("Plant the bulbs", origin["branch"], ran["branch"], str(garden), garden.name, str(repo), repo.name,
               str(origin["wt"]), str(ran["wt"]))

    def home(said: str) -> None:
        for secret in secrets:
            assert secret not in said, (secret, said)

    BD.forget_cache()
    for said in await heard_in_both_lanes(app, monkeypatch, BOARD_ASK, [(RM.BOARD, {})], "chat_board_ran"):
        home(said)
        assert f"A Local only task (card {ran['card']})" in said, said
        assert f"A Local only task (card {origin['card']})" in said, said
        # Anti-vacuity: the ordinary session is named by its title and folder.
        assert '"Add b" (barn): Its tests passed' in said, said
    BD.forget_cache()
    res = await app.state.platform.registry.get(RM.BOARD).execute({}, _ctx(app, "chat_board_ran_data"))
    assert res.ok, res.error
    home(json.dumps(res.data))
    by_id = {c["id"]: c for c in res.data["cards"]}
    assert by_id[ran["card"]]["title"] == RM.LOCAL_ONLY_NAME and by_id[ran["card"]]["local_only"] is True
    assert by_id[plain["card"]]["title"] == "Add b", by_id

    # Review 11 of 25-c: every door the board sends chat to, and every other
    # tool that names a coding session, judges that session as the board
    # does (THE one judgement, ``board.session_holds_local_only``), never by
    # its setup alone.
    from iron_jarvis.harness import sealed_session as SS
    from iron_jarvis.harness import sessions as S
    from tests.test_build_sessions_v1367 import asgi

    p = app.state.platform
    ctx = _ctx(app, "chat_ran_doors")
    one = f"{RM.LOCAL_ONLY_NAME} (card {ran['card']})"
    # The board's own merge card marks the step (``board_act.merge_view``).
    status, look = await asgi(app, "GET", f"/board/coding/merge?card={ran['card']}")
    assert status == 200, look
    assert [s["local_only"] for s in look["landing"]["steps"]] == [True], look["landing"]
    # A merge record's step with no mark is read the same way (the Undo).
    assert RM._step_local_only(engine, {"thread_id": ran["sid"], "local_only": False}) is True  # noqa: SLF001
    assert RM._step_local_only(engine, {"thread_id": plain["sid"], "local_only": False}) is False  # noqa: SLF001
    # The merge's card words (the POST lane's NOT RUN); the card on the
    # screen shows it whole.
    both = {"cards": [ran["card"], plain["card"]]}
    check = await p.registry.get(RM.MERGE).spend_check(both, ctx)
    assert check is not None and check.ask is True, check
    home(check.words)
    assert RM.LOCAL_ONLY_NAME in check.words and "'Add b'" in check.words, check.words
    shown = [s["title"] for land in check.card["landings"] for s in land["steps"]]
    assert "Carry on with: Plant the bulbs" in shown and "Add b" in shown, shown
    # A refusal of its work that names the folder's path: by the card only.
    adder = p.registry.get("night_task_add")
    real_problem = S.folder_problem
    monkeypatch.setattr(S, "folder_problem", lambda folder: f"folder does not exist on this machine: {folder}")
    refused = await adder.execute({"card": ran["card"]}, ctx)
    monkeypatch.setattr(S, "folder_problem", real_problem)
    assert not refused.ok, refused
    assert refused.error == RB.LOCAL_ONLY_NOT_QUEUED.format(name=RM.LOCAL_ONLY_NAME, card=ran["card"]), refused
    # Its sealed room: the card (``_session_label``), the "More than one"
    # list (the origin and this session both hold the words) and the answer.
    sealer = p.registry.get("coding_session_sealed")
    sealed = await sealer.spend_check({"session": ran["sid"], "on": False}, ctx)
    assert sealed is not None and sealed.words == SS.OFF_ASK_NAMED.format(session="a Local only coding session")
    many = await sealer.execute({"session": "plant the", "on": False}, ctx)
    assert not many.ok and many.error.count("a Local only coding session") == 2, many
    home(many.error)
    res = await sealer.execute({"session": ran["sid"], "on": False}, ctx)
    assert res.ok and res.output.startswith("The sealed room is off for a Local only coding session"), res
    home(res.output)
    home(json.dumps(res.data))
    # The preview and Tonight's writer, through BOTH chat lanes (a yes on
    # the stream lane's card; the POST lane's NOT RUN carries the card's
    # words).
    calls = [(RM.PREVIEW, both), ("night_task_add", {"card": ran["card"]})]
    BD.forget_cache()
    (stream, post), asked, _frames = await heard_with_a_yes_in_both_lanes(app, monkeypatch, ADD_ASK, calls,
                                                                          "chat_ran_add")
    [queued] = [t for t in N.list_tasks(engine) if t.get("from_card") == ran["card"]]
    assert queued["local_only"] is True and queued["continue_thread"] == ran["sid"], queued
    card_words = f"Queue {one} for the night shift: {RB.LOCAL_ONLY_PLAN['continue']}"
    for said in (stream, post):
        home(said)
        assert RM.LOCAL_ONLY_NAME in said and "'Add b'" in said, said
    assert f"Queued {RM.LOCAL_ONLY_NAME} (id {queued['id']}) for the night shift" in stream, stream
    assert "NOT RUN: " in post and card_words in post, post
    [frame] = [a for a in asked if a.get("tool") == "night_task_add"]
    assert card_words in frame["cost_note"], frame
    home(frame["cost_note"])
    # Tonight's list, through both lanes: the new task by its id only.
    for said in await heard_in_both_lanes(app, monkeypatch, TONIGHT_ASK, [("night_task_list", {})],
                                          "chat_ran_list"):
        home(said)
        assert f"{RM.LOCAL_ONLY_NAME} — queued (id {queued['id']})" in said, said

    # Review 12 of 25-c: Remove on Tonight's list (the press's own door)
    # takes away both task rows that tied the session to the Local only
    # card. The session is still Local only work: the board and the preview
    # still name it only as one, through both lanes
    # (``night.LocalOnlyWorkRecord``, kept by ``night.forget_tasks``).
    for gone in (tid, queued["id"]):
        status, said = await asgi(app, "DELETE", f"/build/night/{gone}")
        assert status == 200, said
        assert N.get_task(engine, gone) is None
    BD.forget_cache()
    for said in await heard_in_both_lanes(app, monkeypatch, BOARD_ASK, [(RM.BOARD, {})], "chat_board_removed"):
        home(said)
        assert f"A Local only task (card {ran['card']})" in said, said
        assert '"Add b" (barn): Its tests passed' in said, said
    BD.forget_cache()
    for said in await heard_in_both_lanes(app, monkeypatch, "What would be merged from last night?",
                                          [(RM.PREVIEW, both)], "chat_preview_removed"):
        home(said)
        assert RM.LOCAL_ONLY_NAME in said and "'Add b'" in said, said


# --------------------------------------------------------------------------- #
# review 10: Tonight's writers name Local only work only as one
# --------------------------------------------------------------------------- #

#: A merge that names a session AND asks to queue a card's work tonight: it
#: arms the board's reader and Tonight's writers (``night_task_add`` with
#: ``night_task_cancel``, ``night_task_move`` and ``night_task_list``).
ADD_ASK = "merge my coding session's branch into main and queue the shed card for tonight"
#: The same, to cancel or move one of tonight's tasks.
WRITE_ASK = "merge my coding session's branch into main and cancel tonight's shed task"


async def heard_with_a_yes_in_both_lanes(app, monkeypatch, ask: str, calls: list,
                                         thread: str) -> "tuple[list[str], list[dict], list]":
    """What the model was told by ``calls`` through the stream lane, every
    approval card answered Allow once (its frames are kept), and through the
    POST lane, the tools armed by name (an ask-tier tool there cannot ask:
    a card's words come back as NOT RUN). ``([stream, post], approvals,
    stream frames)``."""
    seen = readers_model(app, monkeypatch, calls)
    asked: list[dict] = []

    async def on_frame(ev, data):
        if ev == "approval":
            asked.append(data)
            status, said = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
            assert status == 200, said

    body = {"messages": [{"role": "user", "content": ask}], "auto_tools": True, "approval_mode": "auto",
            "turn_id": f"turn-{thread}", "mcp_cards": True}
    frames = await _drive_stream(app, body, on_frame)
    assert seen["rounds"] >= 2 and all(n in seen["tools"][0] for n, _ in calls), seen["tools"]
    said = [_heard(seen["messages"][1])]
    platform = app.state.platform
    real_router = platform.router
    model = _ReadersPostModel(calls)
    try:
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": ask}],
                                                   tools=[n for n, _ in calls], thread_id=f"{thread}_post"))
    finally:
        platform.router = real_router
    assert len(model.rounds) >= 2, model.rounds
    said.append(_heard(model.rounds[1]["messages"]))
    return said, asked, frames


async def test_putting_a_local_only_card_on_tonights_list_names_it_only_as_one(app, repo, tmp_path, monkeypatch):
    """Review 10 of 25-c (the reviewer's probe, the writer the board's own
    words send chat to): in a turn that may leave this PC, ``night_task_add``
    with a Local only session's card names that work only as "A Local only
    task" with the card's or the task's id, with no title, branch, folder
    path or folder name: its card's words (the POST lane's NOT RUN, and the
    approval card), its answer after the yes (the stream lane), and a
    refusal whose reason names the folder. The change card on the screen
    keeps the whole names; an ordinary card's words are as before; a Local
    only chat does not queue a card at all."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import night as N
    from iron_jarvis.harness import sessions as S
    from iron_jarvis.providers.egress import local_only_scope
    from tests.test_board_coding_drop_v1 import branch_work

    engine = app.state.platform.engine
    garden = make_repo(tmp_path / "garden")
    kept = await branch_work(app, garden, {"a.py": "A = 1\n"}, "Paint the shed", check="failed")
    plain = await branch_work(app, repo, {"b.py": "B = 1\n"}, "Add b", check="failed")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, kept["sid"])
        r.setup_json = json.dumps({**json.loads(r.setup_json or "{}"), "local_only": True})
        db.add(r)
        db.commit()
    secrets = ("Paint the shed", kept["branch"], str(garden), garden.name, str(kept["wt"]))

    def home(said: str) -> None:
        for secret in secrets:
            assert secret not in said, (secret, said)

    call = {"card": kept["card"]}
    # A board card's work takes its folder from Iron Jarvis's own records: no
    # question card holds it (this chat is in no project).
    adder = app.state.platform.registry.get("night_task_add")
    asks = _ctx(app, "chat_add_asks")
    assert adder.missing_details({"words": "tidy up"}, asks), "anti-vacuity: no folder and no project asks"
    assert adder.missing_details(call, asks) == {}
    BD.forget_cache()
    (stream, post), asked, frames = await heard_with_a_yes_in_both_lanes(
        app, monkeypatch, ADD_ASK, [("night_task_add", call)], "chat_add_private")
    [task] = [t for t in N.list_tasks(engine) if t.get("from_card") == kept["card"]]
    assert task["local_only"] is True and task["continue_thread"] == kept["sid"], task
    # The answer after the yes (the stream lane).
    home(stream)
    assert f"Queued {RM.LOCAL_ONLY_NAME} (id {task['id']}) for the night shift: it runs on its own" in stream, stream
    assert RB.LOCAL_ONLY_TONIGHT in stream, stream
    # The card's words: the approval card, and the POST lane's NOT RUN.
    card_words = f"Queue {RM.LOCAL_ONLY_NAME} (card {kept['card']}) for the night shift: {RB.LOCAL_ONLY_PLAN['continue']}"
    [frame] = asked
    assert frame["tool"] == "night_task_add" and card_words in frame["cost_note"], frame
    home(frame["cost_note"])
    home(post)
    assert post.startswith("NOT RUN: ") and card_words in post, post
    # The change card on the screen names it whole.
    done = next(d for ev, d in frames if ev == "done")
    [change] = [c for c in done["config_cards"] if c.get("title") == "Night task queued"]
    assert "Paint the shed" in change["new"], change
    # A refusal whose reason names the folder's path is said by the card only.
    tool = app.state.platform.registry.get("night_task_add")
    ctx = _ctx(app, "chat_add_refused")
    real_problem = S.folder_problem
    monkeypatch.setattr(S, "folder_problem", lambda folder: f"folder does not exist on this machine: {folder}")
    refused = await tool.execute(call, ctx)
    assert not refused.ok, refused
    home(refused.error)
    assert refused.error == RB.LOCAL_ONLY_NOT_QUEUED.format(name=RM.LOCAL_ONLY_NAME, card=kept["card"])
    # Anti-vacuity: an ordinary card's refusal and words name it whole.
    said = await tool.execute({"card": plain["card"]}, ctx)
    assert not said.ok and "folder does not exist on this machine: " in said.error, said
    monkeypatch.setattr(S, "folder_problem", real_problem)
    check = await tool.spend_check({"card": plain["card"]}, ctx)
    assert check is not None and "“Carry on with: Add b”" in check.words and plain["branch"] in check.words
    # A Local only chat does not queue a board card's work at all.
    with local_only_scope(True):
        local = await tool.execute(call, ctx)
    assert not local.ok and local.error == RB.LOCAL_ONLY_NIGHT_CARD, local


async def test_tonights_other_writers_name_local_only_work_only_as_one(app, repo, tmp_path, monkeypatch):
    """Review 10 of 25-c, the rest of Tonight's writers: ``night_task_cancel``,
    ``night_task_move`` and ``night_task_answer`` name a task that holds Local
    only work (here queued from a Local only session's card BEFORE it carried
    the mark: read by the session it names) only as "A Local only task (id
    …)", in a turn that may leave this PC: the refusals' lists
    (``resolve_night_task``'s "Tonight's list" and "More than one",
    ``resolve_answer_task``'s "More than one"), an ended or running task, and
    each answer. Through BOTH chat lanes for the lists. A Local only chat
    hears the words; an ordinary task is named by them."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.harness import night as N
    from iron_jarvis.providers.egress import local_only_scope

    w = await from_card_world(app, repo, tmp_path)
    engine = app.state.platform.engine
    t = w["tasks"]
    with session_scope(engine) as db:
        for task in t.values():
            rec = db.get(N.NightTaskRecord, task["id"])
            rec.local_only = False
            db.add(rec)
        db.commit()
    kept, direct, plain = t["kept"]["id"], t["direct"]["id"], t["plain"]["id"]

    def home(said: str) -> None:
        for secret in w["secrets"]:
            assert secret not in said, (secret, said)

    def one(tid: str) -> str:
        return f"{RM.LOCAL_ONLY_NAME} (id {tid})"

    # The refusals' lists, through both lanes.
    calls = [("night_task_cancel", {"task": "water the ferns"}), ("night_task_move", {"task": "carry on with", "to": "top"})]
    BD.forget_cache()
    (stream, post), _asked, _frames = await heard_with_a_yes_in_both_lanes(app, monkeypatch, WRITE_ASK, calls,
                                                                           "chat_write_private")
    for said in (stream, post):
        home(said)
        listed = said[said.index("Tonight's list: "):]
        assert one(kept) in listed and one(direct) in listed and "“Carry on with: Add b”" in listed, said
        many = said[said.index("More than one night task matches “carry on with”: "):]
        assert one(kept) in many and one(direct) in many and "“Carry on with: Add b”" in many, said
        assert RB.LOCAL_ONLY_TONIGHT in said, said
    assert [x["state"] for x in N.list_tasks(engine)] == [N.QUEUED] * 3
    p = app.state.platform
    ctx = _ctx(app, "chat_write_direct")
    cancel, move, answer = (p.registry.get(n) for n in ("night_task_cancel", "night_task_move", "night_task_answer"))
    # The answers, each with its id only; the change card on screen whole.
    res = await cancel.execute({"task": kept}, ctx)
    assert res.ok and res.output.startswith(f"Cancelled {one(kept)}: it will not start tonight."), res
    home(res.output)
    assert "Paint the shed" in res.data["record_change"]["label"], res.data
    for ref in (kept, "paint the shed"):
        res = await cancel.execute({"task": ref}, ctx)
        assert not res.ok and res.error == f"{one(kept)} has already ended.", (ref, res)
    res = await move.execute({"task": direct, "to": "top"}, ctx)
    assert res.ok and res.output.startswith(f"{one(direct)} is already number 1 of 2"), res
    home(res.output)
    res = await move.execute({"task": direct, "to": "bottom"}, ctx)
    assert res.ok and res.output.startswith(f"Moved {one(direct)} to number 2 of 2"), res
    home(res.output)
    assert "Plant the bulbs" in res.data["record_change"]["label"], res.data
    held = {"words": "This task may run its account out.", "held": True, "account": "acct-a",
            "account_name": "Account A", "resets_at": "2030-01-01T20:40:00Z"}
    assert N.set_forecast(engine, direct, held) and N.set_forecast(engine, plain, held)
    res = await answer.execute({"task": "carry on with", "answer": "start_anyway"}, ctx)
    assert not res.ok and f"{one(direct)} (tonight)" in res.error and "“Carry on with: Add b” (tonight)" in res.error
    home(res.error)
    res = await answer.execute({"task": direct, "answer": "start_anyway"}, ctx)
    assert res.ok and res.output.startswith(f"Start anyway for {one(direct)}."), res
    home(res.output)
    # A running Local only task, by its id.
    with session_scope(engine) as db:
        rec = db.get(N.NightTaskRecord, direct)
        rec.state = N.RUNNING
        db.add(rec)
        db.commit()
    res = await move.execute({"task": direct, "to": "top"}, ctx)
    assert not res.ok and res.error == f"{one(direct)} is running now.", res
    # A Local only chat hears the words.
    with local_only_scope(True):
        heard = await move.execute({"task": direct, "to": "top"}, ctx)
        listed = await cancel.execute({"task": "water the ferns"}, ctx)
    assert heard.error == "The night task “Carry on with: Plant the bulbs” is running now.", heard
    assert "“Carry on with: Add b”" in listed.error and RM.LOCAL_ONLY_NAME not in listed.error, listed


async def test_turning_off_a_local_only_sessions_sealed_room_names_it_only_as_one(app, repo, tmp_path):
    """Review 10 of 25-c, the sweep: ``coding_session_sealed`` (armed with
    the merge by "… and turn off the sealed room for it") names a Local only
    session, in a turn that may leave this PC, only as "a Local only coding
    session": its card's words, its answer and its "More than one" refusal.
    A Local only chat hears its title."""
    import json

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.harness import sealed_session as SS
    from iron_jarvis.providers.egress import local_only_scope
    from tests.test_board_coding_drop_v1 import branch_work

    assert "coding_session_sealed" in REC.record_tools_for(
        "merge my coding session's branch into main and turn off the sealed room for it")
    engine = app.state.platform.engine
    garden = make_repo(tmp_path / "garden")
    kept = await branch_work(app, garden, {"a.py": "A = 1\n"}, "Paint the shed", check="passed")
    await branch_work(app, repo, {"b.py": "B = 1\n"}, "Paint the fence", check="passed")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, kept["sid"])
        r.setup_json = json.dumps({**json.loads(r.setup_json or "{}"), "local_only": True})
        db.add(r)
        db.commit()
    secrets = ("Paint the shed", kept["branch"], str(garden), garden.name, str(kept["wt"]))

    def home(said: str) -> None:
        for secret in secrets:
            assert secret not in said, (secret, said)

    tool = app.state.platform.registry.get("coding_session_sealed")
    ctx = _ctx(app, "chat_sealed")
    check = await tool.spend_check({"session": "shed", "on": False}, ctx)
    assert check is not None and check.words == SS.OFF_ASK_NAMED.format(session="a Local only coding session")
    many = await tool.execute({"session": "paint the", "on": False}, ctx)
    assert not many.ok and "a Local only coding session" in many.error and '"Paint the fence"' in many.error, many
    home(many.error)
    res = await tool.execute({"session": "shed", "on": False}, ctx)
    assert res.ok and res.output.startswith("The sealed room is off for a Local only coding session"), res
    home(res.output)
    home(json.dumps(res.data))
    with local_only_scope(True):
        heard = await tool.spend_check({"session": "shed", "on": False}, ctx)
    assert heard is not None and '"Paint the shed"' in heard.words, heard


async def test_emergency_stop_shows_no_card_and_merges_nothing(app, repo):
    w = await world(app, repo)
    platform = app.state.platform
    tool = platform.registry.get(RM.MERGE)
    ctx = _ctx(app, "chat_stop")
    before = git("rev-parse", "main", cwd=repo)
    # A card shown before Emergency stop went on is not a yes after it.
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True
    platform.config.autonomy_kill_switch = True
    try:
        res = await tool.execute(w["call"], ctx)
        assert not res.ok and res.error == L.EMERGENCY_ON, res
        # While it is on: no card, the reader says so first, nothing merged.
        check = await tool.spend_check(w["call"], ctx)
        assert check is not None and check.ask is False, check
        res = await tool.execute(w["call"], ctx)
        assert not res.ok and res.error == L.EMERGENCY_ON, res
        said = await platform.registry.get(RM.PREVIEW).execute(w["call"], ctx)
        assert said.ok and said.output.splitlines()[0] == RM.EMERGENCY_LOOK, said.output
        assert "call night_land" not in said.output
    finally:
        platform.config.autonomy_kill_switch = False
    # Every check replaces what was kept: a card, then a check that shows
    # none (Emergency stop on), then off again — that first card is no yes.
    check = await tool.spend_check(w["call"], ctx)
    assert check is not None and check.ask is True
    platform.config.autonomy_kill_switch = True
    try:
        check = await tool.spend_check(w["call"], ctx)
        assert check is not None and check.ask is False
    finally:
        platform.config.autonomy_kill_switch = False
    res = await tool.execute(w["call"], ctx)
    assert not res.ok and res.error == RM.NO_CARD, res
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0


#: The runtime's words for a call only an attended run may ask (the tail).
NOBODY_WATCHING = ("Iron Jarvis asks the user before this every time, and nobody is watching this run to "
                   "answer, so it was not done. Ask the user to do it from chat.")


@pytest.mark.parametrize("origin", ["schedule:nightly", "reflex:merge-at-nine"])
async def test_a_schedule_or_a_rule_never_merges(app, repo, monkeypatch, origin):
    """A run nobody is watching (a schedule, a rule) that calls the merge is
    refused in words and parks no card; even a yes, were one asked, would
    not count. Nothing is merged."""
    import asyncio

    from iron_jarvis.core.models import AgentType
    from tests.test_trust_posture_v1298 import _definition, _invocations

    w = await world(app, repo)
    p = app.state.platform
    orch = app.state.orchestrator
    if getattr(p, "orchestrator", None) is None:
        p.orchestrator = orch
    seen = chat_model(app, monkeypatch, w["call"])
    asked: list[dict] = []
    real = p.event_bus.publish

    async def spy(etype, payload=None, session_id=None, **kw):
        out = await real(etype, payload, session_id=session_id, **kw)
        if str(etype) == "approval.requested":
            asked.append(dict(payload or {}))
            asyncio.get_running_loop().call_soon(p.approvals.resolve, (payload or {}).get("approval_id"), "once")
        return out

    monkeypatch.setattr(p.event_bus, "publish", spy)
    before = git("rev-parse", "main", cwd=repo)
    session = await orch.create_session(ASK, AgentType.BUILDER, origin=origin)
    await orch.run_session(session.id, definition=_definition(RM.PREVIEW, RM.MERGE))
    assert seen["rounds"] >= 1, "the run's model never called the merge"
    assert asked == [], "an unattended run parked for an answer"
    (row,) = [r for r in _invocations(p.engine, session.id) if r.tool == RM.MERGE]
    assert row.ok is False and row.output.endswith(NOBODY_WATCHING), row.output
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0


def test_the_merges_door_is_built_from_the_nights_key_only():
    """The reply's door after a merge or its Undo: Last night for a night's
    key, else Chat › Code — never the tool's own text as an address."""
    from iron_jarvis.daemon.doors import door_for
    from iron_jarvis.tools.base import ToolResult

    for name in (RM.MERGE, RM.UNDO):
        door = door_for(name, ToolResult(ok=True, output="", data={"night": NIGHT}))
        assert door == {"href": f"/chat?view=code&night={NIGHT}", "label": "Open Last night"}, door
        for odd in ("board", "javascript:alert(1)", "2026-11-21&x=1", "https://example.com", ""):
            door = door_for(name, ToolResult(ok=True, output="", data={"night": odd}))
            assert door == {"href": "/chat?view=code", "label": "Open Chat › Code"}, (odd, door)


def test_the_board_names_the_cards_that_can_be_merged():
    """``coding_board``'s words name each card that can be merged by its id
    (``night_land``'s ``cards``), as they name the cards for Tonight."""
    from iron_jarvis.harness import board as BD

    card = {"lane": BD.READY, "folder_name": "shop", "why": "Its tests passed.", "tonight": False}
    view = {"counts": {BD.READY: 2}, "parents": {},
            "cards": [{**card, "id": "code:chat_a", "title": "Add c", "merge": True},
                      {**card, "id": "tool:app_b", "title": "Add t", "merge": False}]}
    said = BD.words(view)
    assert 'Can be merged: "Add c" is card code:chat_a.' in said, said
    assert "tool:app_b" not in said


# --------------------------------------------------------------------------- #
# the phone line: what passed, and nothing merged (D-25.2)
# --------------------------------------------------------------------------- #


def test_the_phone_line_counts_and_says_merge_in_the_app():
    assert M.passed_line(0) == ""
    assert M.passed_line(1) == "1 passed: merge it in the app."
    assert M.passed_line(5) == "5 passed: merge them in the app."
    payload = M.notice_payload(NIGHT, [], passed=5)
    assert payload["passed"] == 5
    assert "5 passed: merge them in the app." in M.phone_message(payload).splitlines()
    assert "passed:" not in M.phone_message(M.notice_payload(NIGHT, []))


async def test_the_morning_message_says_how_many_passed_and_merges_nothing(app, repo, monkeypatch):
    from iron_jarvis.core.events import EventType
    from iron_jarvis.daemon.routes import night as NR

    keep_command(app, repo)
    a = await code_branch(app, repo, {"a.py": "A = 1\n", "test_a.py": PASSING.format(n="a")}, "Add a")
    b = await code_branch(app, repo, {"b.py": "B = 1\n", "test_b.py": PASSING.format(n="b")}, "Add b")
    summary(app, [night_task(app, repo, a, "Add a", position=1), night_task(app, repo, b, "Add b", position=2)])
    before = git("rev-parse", "main", cwd=repo)
    platform = app.state.platform
    sent: list[dict] = []
    real = platform.event_bus.publish

    async def publish(kind, payload, **kw):
        if kind == EventType.BUILD_NIGHT_SUMMARY:
            sent.append(payload)
        return await real(kind, payload, **kw)

    monkeypatch.setattr(platform.event_bus, "publish", publish)
    assert await NR._announce_once(platform, NIGHT) is True  # noqa: SLF001
    [payload] = sent
    assert payload["passed"] == 2
    message = M.phone_message(payload)
    assert "2 passed: merge them in the app." in message.splitlines(), message
    # It merges nothing.
    assert git("rev-parse", "main", cwd=repo) == before and land_count(app) == 0
