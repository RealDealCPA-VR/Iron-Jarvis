"""H-16 (fixes H-11, v1.707.1): a coding session's Send never goes unchecked.

H-11 kept each chat card's mark (what the card named) by chat and computer
and read a missing mark as "" (``self._seen.pop(key, "")``), which
``_send_package`` did not check at all (``if seen and ...``). So a Send
whose mark was gone went with whatever was in the session's folder NOW,
carrying a file no card named. A validator found two ways (2026-12-10): the
stream lane runs every spend check of a round before any card or run, so
two Sends asked in one round to the same computer had two cards and ONE
mark, and the second went unchecked; and a mark pushed out of the 64 kept
by other cards did the same. The page's Send with no mark ("an older page")
was not checked either.

H-16: a Send with no mark is REFUSED, never unchecked. Each chat card's
mark is kept for ITS OWN call (the call's arguments, the same object from
the spend check to the run in every lane) and taken by that call's run
only; ``seen`` is a required argument of every function on the send path.
Every door that can send a coding session, through the real door:

  D1 the chat tool (the real ``SendToComputerTool`` over 41-c's in-process
     network): two Sends in one round each check their own card; a Send
     with no card, an evicted mark, a card of another call, or a second
     Send on one card is refused in words and sends nothing;
  D2 the stream lane (Chat › Code's own reply; the chat page's): the same,
     with the real tool, the real ``send_chat`` and a stub only where the
     bytes would leave (``_send_claimed``);
  D3 the POST lane (the phone, a script; H-17: through ``router.complete``):
     not armed by the caller, it never runs; armed under any approval level
     but Don't ask, refused in words; armed under Don't ask, it sends what
     the session held when it was asked for, and nothing that changed since;
  D4 the page's Send (``POST /peers/{name}/hand-over``: Chat › Code's and
     Build › Code's ⋯ menus): no mark (an older page), ``UNNAMED``, a mark
     the session never had; a second Send of one card while the first is
     out;
  D5 the phone's door refuses the page's Send path;
  D6 a card whose names are no longer kept on this PC (pushed out of the 32
     kept) takes its mark with it: its Send is refused;
  D7 the count past the 500 names (``more``).
"""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.agents import hand_over as HO
from iron_jarvis.agents import hand_over_code as HC
from tests.test_next_leaps_41c_hand_over import (  # noqa: F401 — fixtures
    A_HOST,
    B_HOST,
    _client,
    _hand_overs_sent,
    _pair,
    _settled,
    _two,
    lan,
)
from tests.test_next_leaps_41d_h11_card_names import _a_desk_that_takes_hand_overs, pytestmark  # noqa: F401
from tests.test_next_leaps_41d_hand_over_code import _DeskModel, _g, _hosted, _repo, _session

LATER = "later.txt"
#: The page's Send with no mark (a page opened before this release).
OLDER_PAGE = ("This page was opened before Iron Jarvis was updated, so its card could not say what would go and "
              "nothing was sent. Reload the page, then send it again.")


def _write_later(repo: Path) -> None:
    """A file written after the card was read: no card named it."""
    (repo / LATER).write_text("written after the card\n", encoding="utf-8", newline="\n")


def _rows_out(app: Any) -> int:
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.peers.models import HandOverRecord

    with session_scope(app.state.platform.engine) as db:
        return len([r for r in db.exec(select(HandOverRecord)) if r.direction == "out"])


def _nothing_left(net: Any, app: Any) -> None:
    assert _hand_overs_sent(net) == [], "no hand-over over the wire"
    assert not any(c["method"] == "PUT" for c in net.calls), "no file over the wire"
    assert _rows_out(app) == 0, "no hand-over row"


# --------------------------------------------------------------------------- #
# D1 — the chat tool, through the real tool and 41-c's two apps
# --------------------------------------------------------------------------- #


async def test_two_sends_asked_in_one_round_each_check_their_own_card(tmp_path, lan):
    """The validator's probe: both cards are read before either runs (as the
    stream lane does), then a file is written. Each run checks the mark ITS
    card was shown with: both are refused, nothing goes; the next card names
    the file and its Send sends."""
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _repo(tmp_path)
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    first, second = {"computer": "desk"}, {"computer": "desk"}
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        c1 = await tool.spend_check(first, ctx)
        c2 = await tool.spend_check(second, ctx)
        assert LATER not in json.dumps([c1.pc_detail, c2.pc_detail])
        _write_later(repo)
        o1 = await tool.execute(first, ctx)
        o2 = await tool.execute(second, ctx)
        assert (o1.ok, o1.error) == (False, HC.CHANGED_SINCE), o1
        assert (o2.ok, o2.error) == (False, HC.CHANGED_SINCE), o2
        _nothing_left(net, a)
        third = {"computer": "desk"}
        again = await tool.spend_check(third, ctx)
        assert {"path": LATER, "how": "new"} in again.pc_detail["files"]
        out = await tool.execute(third, ctx)
        assert out.ok is True and out.output == HC.sent_line("desk"), out
        await _settled(b)
    assert len(_hand_overs_sent(net)) == 1


@pytest.mark.parametrize("how", ["no_card", "evicted", "another_calls_card", "second_send"])
async def test_a_chat_send_with_no_card_of_its_own_is_refused_and_sends_nothing(tmp_path, lan, how):
    """A Send whose call has no mark: it never had a card, its mark was
    pushed out by 64 newer cards, the card was another call's (the same
    chat and computer), or its card's one Send already ran. Each is refused
    with ``NOT_NAMED``, never sent with whatever is in the folder now (here
    a file written after the card)."""
    from iron_jarvis.peers.hand_over_tool import SEEN_KEPT, SendToComputerTool

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _repo(tmp_path)
    tid = _session(a, repo)
    tool = SendToComputerTool(a.state.platform)
    ctx = SimpleNamespace(thread_id=tid)
    args = {"computer": "desk"}
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        if how != "no_card":
            await tool.spend_check(args, ctx)
        if how == "evicted":
            # Newer cards (other chats): the real check, each keeps a mark.
            for i in range(SEEN_KEPT):
                await tool.spend_check({"computer": "desk"}, SimpleNamespace(thread_id=f"chat_other_{i}"))
        if how == "another_calls_card":
            args = {"computer": "desk"}
        _write_later(repo)
        if how == "second_send":
            first = await tool.execute(args, ctx)
            assert (first.ok, first.error) == (False, HC.CHANGED_SINCE), first
            # The folder is as the card named it again; the card's one Send ran.
            (repo / LATER).unlink()
        out = await tool.execute(args, ctx)
    assert (out.ok, out.error) == (False, HC.NOT_NAMED), out
    _nothing_left(net, a)


def test_every_function_on_the_send_path_requires_the_mark():
    """No default for ``seen``: a caller that forgets it is a TypeError, never
    an unchecked Send."""
    for fn in (HO.send_chat, HO._send_package):
        param = inspect.signature(fn).parameters["seen"]
        assert param.default is inspect.Parameter.empty, fn.__name__
        assert param.kind is inspect.Parameter.KEYWORD_ONLY, fn.__name__


# --------------------------------------------------------------------------- #
# D2 / D6 — the stream lane (Chat › Code's own reply), the real tool
# --------------------------------------------------------------------------- #


def _stream_lane(tmp_path, monkeypatch):
    import iron_jarvis.daemon.routes.chat as chat_routes
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "laptop"))
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    _a_desk_that_takes_hand_overs(app)
    repo = _repo(tmp_path)
    tid = _session(app, repo)
    left: list[str] = []

    async def no_wire(platform, store, peer, pkg, rec_id):
        # Where the bytes would leave this PC: recorded, never sent.
        left.append(pkg.thread_id)
        return {"ok": True, "status": 200, "words": HC.sent_line(str(peer.name)), "id": "h1"}

    monkeypatch.setattr(HO, "_send_claimed", no_wire)
    return app, repo, tid, left


def test_two_sends_in_one_round_of_the_stream_lane_each_check_their_own_card(tmp_path, monkeypatch):
    """Through the REAL stream lane, the real tool and the real
    ``send_chat``: the model asks ``send_to_computer`` twice in one round, a
    file is written while the first card shows, and both cards are allowed.
    Each Send checks its own card: both refused, nothing leaves, no row."""
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_generate_media_tool_v1346 import _body, _cards, _finished, _script, _stream

    app, repo, tid, left = _stream_lane(tmp_path, monkeypatch)
    _script(app, [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"}),
                  ToolCall(id="s2", name="send_to_computer", arguments={"computer": "desk"})])
    frames = _stream(app, _body("send this session to my desk", thread_id=tid), answer="once",
                     on_card=lambda card: _write_later(repo))
    assert len(_cards(frames)) == 2
    steps = _finished(frames, "send_to_computer")
    assert [(s["ok"], s["output"]) for s in steps] == [(False, HC.CHANGED_SINCE)] * 2, steps
    assert left == [] and _rows_out(app) == 0


def test_a_stream_lane_send_whose_mark_was_pushed_out_is_refused(tmp_path, monkeypatch):
    """The card's mark pushed out by 64 newer cards (the real check, other
    chats) between the card and its run: refused ``NOT_NAMED``."""
    from iron_jarvis.peers.hand_over_tool import SEEN_KEPT
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_generate_media_tool_v1346 import _body, _finished, _script, _stream

    app, repo, tid, left = _stream_lane(tmp_path, monkeypatch)
    tool = app.state.platform.registry.get("send_to_computer")
    real = tool.spend_check

    async def then_newer_cards(args, ctx):
        check = await real(args, ctx)
        for i in range(SEEN_KEPT):
            await real({"computer": "desk"}, SimpleNamespace(thread_id=f"chat_other_{i}"))
        return check

    monkeypatch.setattr(tool, "spend_check", then_newer_cards)
    _script(app, [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})])
    frames = _stream(app, _body("send this session to my desk", thread_id=tid), answer="once",
                     on_card=lambda card: _write_later(repo))
    (step,) = _finished(frames, "send_to_computer")
    assert (step["ok"], step["output"]) == (False, HC.NOT_NAMED), step
    assert left == [] and _rows_out(app) == 0


def test_a_card_whose_names_are_no_longer_kept_takes_its_mark_with_it(tmp_path, monkeypatch):
    """D6: the page shows a card's names from memory, the newest 32 kept. A
    card whose names were pushed out says so (the page's line) and its Send
    is refused: the mark goes with the names. The card's frame says it names
    changes on this PC (``names_on_pc``), so the page knows to say it."""
    from iron_jarvis.providers.adapters.base import ToolCall
    from iron_jarvis.tools.base import PC_DETAILS_KEPT, hold_pc_detail, pc_detail_of
    from tests.test_generate_media_tool_v1346 import _body, _cards, _finished, _script, _stream

    app, repo, tid, left = _stream_lane(tmp_path, monkeypatch)
    pushed: list[str] = []

    def newer_cards(card: dict) -> None:
        assert pc_detail_of(card["id"]) is not None
        for i in range(PC_DETAILS_KEPT):
            hold_pc_detail(f"ap_newer_{i}", {"files": [], "more": 0, "submodule_note": ""})
        pushed.append(card["id"])

    _script(app, [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})])
    frames = _stream(app, _body("send this session to my desk", thread_id=tid), answer="once",
                     on_card=newer_cards)
    (card,) = _cards(frames)
    assert card.get("names_on_pc") is True, card
    assert pushed == [card["id"]] and pc_detail_of(card["id"]) is None
    (step,) = _finished(frames, "send_to_computer")
    assert (step["ok"], step["output"]) == (False, HC.NOT_NAMED), step
    assert left == [] and _rows_out(app) == 0


def test_a_card_that_names_nothing_on_this_pc_says_so_in_its_frame(tmp_path, monkeypatch):
    """A plain chat's card names no change: its frame carries no
    ``names_on_pc``, so the page draws no line about names."""
    import iron_jarvis.daemon.routes.chat as chat_routes
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_generate_media_tool_v1346 import _body, _cards, _script, _stream

    app = create_app(str(tmp_path / "laptop"))
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    _script(app, [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})])
    frames = _stream(app, _body("send this chat to my desk"), answer="deny")
    (card,) = _cards(frames)
    assert "names_on_pc" not in card, card


# --------------------------------------------------------------------------- #
# D3 — the POST lane (the phone, a script). H-17: driven through the POST
# lane's OWN model call (``router.complete``; H-16's test patched
# ``router.stream``, which this lane never calls, so it fell to the demo model
# and stayed green with the lane's guard removed). The POST lane shows no
# card: a Send runs only when the CALLER armed the tool, and then only under
# Don't ask, with what the session held when it was asked for.
# --------------------------------------------------------------------------- #


class _PostModel:
    """The POST lane's model, a stand-in: round one asks ``send_to_computer``
    once, round two answers. Counts its calls (the turn really reached it)."""

    def __init__(self) -> None:
        self.asked = 0

    async def complete(self, **kw):
        from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
        from iron_jarvis.providers.router import RouteResult

        self.asked += 1
        if self.asked == 1:
            call = ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})
            return RouteResult(LLMResponse(text="", tool_calls=[call], usage={}), "mock", "mock")
        return RouteResult(LLMResponse(text="Done.", tool_calls=[], usage={}), "mock", "mock")


def _post_turn(tmp_path, monkeypatch, *, mode: str, armed: bool, after_check=None, others=()):
    """One POST-lane turn in the coding session, the model asking for the
    Send. ``after_check`` runs right after the call's own spend check (the
    moment the Send is asked for). Returns ``(app, repo, tid, left, ran, model)``."""
    from iron_jarvis.daemon.chat_turn import run_chat_turn
    from iron_jarvis.daemon.schemas import ChatBody

    app, repo, tid, left = _stream_lane(tmp_path, monkeypatch)
    p = app.state.platform
    model = _PostModel()
    monkeypatch.setattr(p.router, "complete", model.complete)
    tool = p.registry.get("send_to_computer")
    ran: list[dict] = []
    real_execute, real_check = tool.execute, tool.spend_check

    async def execute(args, ctx):
        ran.append(dict(args))
        return await real_execute(args, ctx)

    async def spend_check(args, ctx):
        check = await real_check(args, ctx)
        if after_check is not None:
            after_check(repo)
        return check

    monkeypatch.setattr(tool, "execute", execute)
    monkeypatch.setattr(tool, "spend_check", spend_check)
    body = ChatBody(messages=[{"role": "user", "content": "send this session to my desk"}], thread_id=tid,
                    auto_tools=True, tools=[*others, *(["send_to_computer"] if armed else [])],
                    approval_mode=mode)
    asyncio.run(run_chat_turn(p, {}, body))
    assert model.asked == 2, "the turn reached the POST lane's own model call, and its answer"
    return app, repo, tid, left, ran, model


@pytest.mark.parametrize("others", [(), ("read_file",)], ids=["nothing_armed", "another_tool_armed"])
@pytest.mark.parametrize("mode", ["approve_for_me", "yolo"])
def test_the_post_lane_never_runs_a_send_its_caller_did_not_arm(tmp_path, monkeypatch, mode, others):
    """Not armed by the caller (the words alone arm it only in the stream
    lane, as a card): the model's call is refused before the tool runs, at
    every approval level, Don't ask included, with nothing armed or with
    another tool armed (the registry's armed gate); nothing leaves."""
    app, repo, tid, left, ran, _m = _post_turn(tmp_path, monkeypatch, mode=mode, armed=False, others=others)
    assert ran == [], "the tool never ran"
    assert not any(r.ok for r in _ledger_rows(app.state.platform))
    assert left == [] and _rows_out(app) == 0


@pytest.mark.parametrize("mode", ["approve_for_me", "always_ask", "accept_edits", "auto"])
def test_the_post_lane_refuses_an_armed_send_in_words_unless_dont_ask(tmp_path, monkeypatch, mode):
    """Armed by the caller, under any approval level but Don't ask: the
    call asks every time and this lane shows no card, so it is refused in
    words through the ledger's deny path; the tool never runs."""
    from iron_jarvis.daemon.chat_turn import ONCE_NOT_ASKED_TAIL

    app, repo, tid, left, ran, _m = _post_turn(tmp_path, monkeypatch, mode=mode, armed=True)
    assert ran == [], "refused before it runs"
    (row,) = _ledger_rows(app.state.platform)
    assert row.ok is False and ONCE_NOT_ASKED_TAIL in (row.output or ""), row.output
    assert "Send this coding session to desk" in (row.output or ""), row.output
    assert left == [] and _rows_out(app) == 0


def test_under_dont_ask_an_armed_post_lane_send_goes_with_what_the_session_held_when_asked(tmp_path, monkeypatch):
    """Armed by the caller under Don't ask (the owner's standing choice: no
    asks): no card, and the Send goes, with what the session held when the
    Send was asked for (the call's own check keeps that mark)."""
    app, repo, tid, left, ran, _m = _post_turn(tmp_path, monkeypatch, mode="yolo", armed=True)
    assert len(ran) == 1
    (row,) = _ledger_rows(app.state.platform)
    assert (row.ok, row.output) == (True, HC.sent_line("desk")), (row.ok, row.output)
    assert left == [tid] and _rows_out(app) == 1


def test_under_dont_ask_a_post_lane_send_refuses_what_changed_after_it_was_asked_for(tmp_path, monkeypatch):
    """The same, with a file written right after the Send was asked for: the
    session no longer holds what it held then, so nothing goes."""
    app, repo, tid, left, ran, _m = _post_turn(tmp_path, monkeypatch, mode="yolo", armed=True,
                                               after_check=_write_later)
    assert len(ran) == 1
    (row,) = _ledger_rows(app.state.platform)
    assert (row.ok, row.output) == (False, HC.CHANGED_SINCE), (row.ok, row.output)
    assert left == [] and _rows_out(app) == 0


# --------------------------------------------------------------------------- #
# D4 / D5 — the page's Send (Chat › Code's and Build › Code's ⋯ menus)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ["chat_code", "build_code"])
async def test_the_pages_send_with_no_mark_or_a_wrong_one_is_refused_and_sends_nothing(
    tmp_path, lan, monkeypatch, kind
):
    """The page's Send (Chat › Code's and Build › Code's ⋯ menus). Each card
    read carries a token of its own for what it named, taken by ONE Send.
    No mark (a page opened before H-11), ``UNNAMED``, a token never made, a
    token of another chat or computer, a token pushed out by newer cards,
    and a second Send of one card are each refused in words, and nothing
    leaves: no hand-over row, nothing over the wire. A fresh card sends."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _DeskModel().stream
    repo = _repo(tmp_path)
    sid = _session(a, repo) if kind == "chat_code" else _hosted(a, repo)
    other = _session(a, _repo(tmp_path, "other-repo"))

    async def card(thread_id: str = sid) -> str:
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": thread_id})).json()
        assert view["refusal"] == "" and len(view["code"]["seen"]) == 32, view
        return view["code"]["seen"]

    async def send(seen: Any, thread_id: str = sid, to: str = "desk"):
        body = {"thread_id": thread_id} if seen is None else {"thread_id": thread_id, "seen": seen}
        return await ca.post(f"/peers/{to}/hand-over", json=body)

    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        own = await card()
        for seen, words in (
            (None, OLDER_PAGE),            # an older page posts no mark
            ("", OLDER_PAGE),
            (HC.UNNAMED, HC.NOT_NAMED),
            ("0" * 32, HC.CARD_GONE),      # a token never made
            ("not a mark", HC.CARD_GONE),
            (await card(other), HC.CARD_GONE),  # another chat's card
        ):
            r = await send(seen)
            assert (r.status_code, r.json().get("detail")) == (409, words), (seen, r.text)
        # Another chat's Send with THIS card's token: refused, and the token
        # is still this card's.
        r = await send(own, thread_id=other)
        assert (r.status_code, r.json()["detail"]) == (409, HC.CARD_GONE), r.text
        # The session changed after this card was read.
        _write_later(repo)
        r = await send(own)
        assert (r.status_code, r.json()["detail"]) == (409, HC.CHANGED_SINCE), r.text
        # A token pushed out by newer cards (the cap made small).
        monkeypatch.setattr(HO, "MARKS_KEPT", 2)
        old = await card()
        await card()
        await card()
        r = await send(old)
        assert (r.status_code, r.json()["detail"]) == (409, HC.CARD_GONE), r.text
        monkeypatch.setattr(HO, "MARKS_KEPT", 256)
        _nothing_left(net, a)
        # A fresh card names the file and sends; the same card's second Send
        # is refused and sends nothing more, whenever it comes.
        fresh = await card()
        r = await send(fresh)
        assert r.status_code == 200, r.text
        await _settled(b)
        again = await send(fresh)
        assert (again.status_code, again.json()["detail"]) == (409, HC.CARD_GONE), again.text
    assert len(_hand_overs_sent(net)) == 1


def test_the_phones_door_refuses_the_pages_send():
    from iron_jarvis.phone import allowed

    for method, path in (("POST", "/peers/{name}/hand-over"), ("GET", "/peers/{name}/hand-over"),
                         ("GET", "/peers/asks/{ask_id}/names")):
        refused = allowed.refusal_for(method, path)
        assert refused is not None and refused.key == "computers", (method, path)


# --------------------------------------------------------------------------- #
# D7 — the count past the 500 names
# --------------------------------------------------------------------------- #


async def test_a_session_of_more_than_500_changes_names_500_and_counts_the_rest(tmp_path, lan, monkeypatch):
    from iron_jarvis.peers.hand_over_tool import SendToComputerTool, card_detail

    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    repo = tmp_path / "work" / "many"
    repo.mkdir(parents=True)
    _g(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("Many\n", encoding="utf-8", newline="\n")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "-m", "First")
    many = HC.VIEW_NAMES + 3
    for i in range(many):
        (repo / f"n{i:04d}.txt").write_text(f"{i}\n", encoding="utf-8", newline="\n")
    tid = _session(a, repo)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        # The page's card (the menu's Send), then the chat's, asked from the
        # session's own running reply.
        view = (await ca.get("/peers/desk/hand-over", params={"thread_id": tid})).json()
        monkeypatch.setattr(HC, "session_running", lambda thread_id: thread_id == tid)
        check = await SendToComputerTool(a.state.platform).spend_check(
            {"computer": "desk"}, SimpleNamespace(thread_id=tid))
    assert view["code"]["changes"] == many
    assert len(view["code"]["files"]) == HC.VIEW_NAMES and view["code"]["more"] == 3, view["code"]["more"]
    assert view["code"]["files"][0] == {"path": "n0000.txt", "how": "new"}
    assert card_detail(view)["more"] == 3
    assert f"and {many} uncommitted changes (" in check.words, check.words
    assert check.pc_detail["more"] == 3 and len(check.pc_detail["files"]) == HC.VIEW_NAMES


def test_a_cards_token_is_taken_only_by_a_send_of_its_own_chat_to_its_own_computer():
    """``_card_refusal`` read on its own: a token is bound to the chat and
    the computer its card named, and taken once."""
    pkg = SimpleNamespace(thread_id="chat_1", code_seen="a" * 32)
    desk, studio = SimpleNamespace(name="Desk"), SimpleNamespace(name="studio")
    token = HO._hold_mark("chat_1", "desk", "a" * 32)
    assert HO._card_refusal(pkg, studio, token) == HC.CARD_GONE, "another computer"
    assert HO._card_refusal(SimpleNamespace(thread_id="chat_2", code_seen="a" * 32), desk, token) == HC.CARD_GONE
    assert HO._card_refusal(pkg, desk, token) == "", "its own chat and computer"
    assert HO._card_refusal(pkg, desk, token) == HC.CARD_GONE, "taken once"
    changed = HO._hold_mark("chat_1", "desk", "b" * 32)
    assert HO._card_refusal(pkg, desk, changed) == HC.CHANGED_SINCE
    assert HO._card_refusal(pkg, desk, "") == OLDER_PAGE == HC.OLDER_PAGE
    assert HO._card_refusal(pkg, desk, HC.UNNAMED) == HC.NOT_NAMED
    assert HC.CARD_GONE == ("This card was already used to send, or is too old to send from, so nothing was sent. "
                            "Look at the card again, then send it.")


# --------------------------------------------------------------------------- #
# D8 — an attended agent run (a run asked in a chat), the real runtime
# --------------------------------------------------------------------------- #


def _ledger_rows(platform: Any) -> list[Any]:
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation

    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.tool == "send_to_computer")))
        for r in rows:
            db.expunge(r)
        return rows


@pytest.mark.parametrize("how", ["changed", "two_in_one_step", "evicted", "fresh"])
async def test_an_agent_run_asked_in_a_coding_sessions_chat_checks_its_own_card(tmp_path, monkeypatch, how):
    """The agent runtime is a door too: a run asked in a coding session's
    chat (``chat_thread_id``, attended) is armed with ``send_to_computer``,
    runs every spend check of a step (``spend_checks_for``) before its
    pauses, then ``registry.invoke`` with the same call. Each Send checks
    the card ITS pause was shown with: a file written while the card shows
    is refused (``CHANGED_SINCE``), two Sends in one step each check their
    own card, a card pushed out by newer cards is refused (``NOT_NAMED``),
    and nothing leaves; a fresh card with nothing changed sends."""
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.types import AgentDefinition
    from iron_jarvis.core.events import EventType
    from iron_jarvis.core.models import AgentType, SessionStatus
    from iron_jarvis.peers.hand_over_tool import SEEN_KEPT
    from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
    from iron_jarvis.providers.adapters.mock import MockLLMAdapter

    app, repo, tid, left = _stream_lane(tmp_path, monkeypatch)
    p = app.state.platform
    calls = [ToolCall(id="s1", name="send_to_computer", arguments={"computer": "desk"})]
    if how == "two_in_one_step":
        calls.append(ToolCall(id="s2", name="send_to_computer", arguments={"computer": "desk"}))
    script = [LLMResponse(tool_calls=calls, finish_reason="tool_use"), LLMResponse(text="Done.", finish_reason="stop")]
    p.providers.register("mock", lambda model=None: MockLLMAdapter(script=list(script)))
    if how == "evicted":
        tool = p.registry.get("send_to_computer")
        real = tool.spend_check

        async def then_newer_cards(args, ctx):
            check = await real(args, ctx)
            for i in range(SEEN_KEPT):
                await real({"computer": "desk"}, SimpleNamespace(thread_id=f"chat_other_{i}"))
            return check

        monkeypatch.setattr(tool, "spend_check", then_newer_cards)
    asked: list[dict] = []

    def answer(e: Any) -> None:
        if e.type == EventType.APPROVAL_REQUESTED:
            asked.append(dict(e.payload))
            if how != "fresh" and len(asked) == 1:
                _write_later(repo)
            p.approvals.resolve(e.payload["approval_id"], "once")

    p.event_bus.add_handler(answer)
    orch = Orchestrator(p)
    s = await orch.create_session("send this session to my desk", AgentType.BUILDER,
                                  chat_thread_id=tid, origin="chat")
    defn = AgentDefinition(type=AgentType.BUILDER, system_prompt="t", tools=["send_to_computer"])
    done = await asyncio.wait_for(orch.run_session(s.id, defn), timeout=60)
    assert done.status is SessionStatus.COMPLETED
    assert len(asked) == len(calls), asked
    rows = _ledger_rows(p)
    assert len(rows) == len(calls), rows
    if how == "fresh":
        assert [(r.ok, r.output) for r in rows] == [(True, HC.sent_line("desk"))], rows
        assert left == [tid] and _rows_out(app) == 1
        return
    want = HC.NOT_NAMED if how == "evicted" else HC.CHANGED_SINCE
    assert [(r.ok, r.output) for r in rows] == [(False, want)] * len(calls), [(r.ok, r.output) for r in rows]
    assert left == [] and _rows_out(app) == 0
