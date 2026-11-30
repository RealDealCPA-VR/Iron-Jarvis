"""Keeping a chat's once-only blocks in place (v1.630.0): a SAVED chat, as the
page runs it, through BOTH chat lanes.

The page saves the chat after every reply. That alone moves a live figure in
what Iron Jarvis says about itself ("Past conversations: N indexed"), and
agents' states and note titles move on their own. So while a chat is being
continued, its instructions carry the standing text it was last sent,
exactly; the live figures are worked out afresh at the next break (a changed
tool list, a changed message, another answerer).

Also here: the parts of "What is filling this chat" add up to its meter with
the blocks sent again counted, and the cases in which nothing is held (a
skill's description, a message cut to fit, the page, a pointed-to chat, an
app's resource, a request cut to fit after a refusal, a server that moved,
a coding session's reply in the chat).

Through the real app, the real lanes, the real router and the real registry;
only the model server is a stand-in (``tests/_keep_notes.Server``). Nothing
here sleeps and nothing is called over a network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time as real_time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.context import prefix as P
from iron_jarvis.context.budget import estimate_tokens
from iron_jarvis.daemon import chat_prefix, chat_turn
from iron_jarvis.envelope import outcomes as O
from iron_jarvis.memory import index_block
from iron_jarvis.providers.manager import ProviderManager
from tests._keep_notes import BLOCK_MARK, MODEL, OwnChat, blocks_in, switch_on, user_at, whole
from tests.test_intel_07_stable_prefix import (  # noqa: F401 — _the_date pins the date here too
    FILE_MARK, LANES, _held_anywhere, _the_date, once_of,
)
from tests.test_keep_notes_lanes import ASKS, _files_holding

ROSTER_MARK = "ZQXROSTERSTATE"
TOOLS_ASK = "list the files in this folder and read ledger.txt"


@pytest.fixture(autouse=True)
def _the_clock(monkeypatch):
    monkeypatch.setattr(O, "now", lambda: datetime(2031, 2, 3, 9, 30, tzinfo=timezone.utc))


class World:
    """What moves on its own between two replies: an agent's state, a note's
    title, and the clock the memory index reads its counts by."""

    def __init__(self, monkeypatch, agents=("helper",)) -> None:
        self.n = 1
        self.ahead = 0.0
        self.real_index: list[str] = []
        #: Who is on the Agents page, and which of them are paused.
        self.agents: list[str] = list(agents)
        self.paused: set[str] = set()
        from iron_jarvis.agents import roster

        def block(platform, **kw) -> str:
            lines = ["# Who can take this work"]
            for name in self.agents:
                state = "(paused)" if name in self.paused else f"(busy, {self.n}% over {self.n} runs) {ROSTER_MARK}"
                lines.append(f"- {name} {state}")
            return "\n".join(lines) if self.agents else ""

        monkeypatch.setattr(roster, "roster_block", block)
        real = index_block.memory_index_block

        def index(platform, **kw):
            text = real(platform, **kw) or "# What I can remember"
            self.real_index.append(text)
            return text + f"\n- Recent notes: note number {self.n}"

        monkeypatch.setattr(index_block, "memory_index_block", index)
        world = self

        class _Time:
            def __getattr__(self, name):
                return getattr(real_time, name)

            @staticmethod
            def monotonic() -> float:
                return real_time.monotonic() + world.ahead

        monkeypatch.setattr(index_block, "time", _Time())

    def move(self) -> None:
        """A minute passes, the agent did more work and a new note was written."""
        self.n += 1
        self.ahead += 61.0


def _saved(chat: OwnChat) -> str:
    """A saved chat, as the page makes one."""
    saved = chat.client.put("/chat/threads/new", json={"title": "Keep", "messages": []})
    assert saved.status_code == 200, saved.text[:300]
    chat.thread = saved.json()["id"]
    return chat.thread


def _save(chat: OwnChat) -> None:
    """The page's save after a reply: the whole conversation so far."""
    r = chat.client.put(f"/chat/threads/{chat.thread}", json={"messages": chat.history})
    assert r.status_code == 200, r.text[:300]


# --------------------------------------------------------------------------- #
# 1. while a chat continues, its standing text is the one it was last sent
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_a_saved_chats_instructions_do_not_change_under_it(tmp_path, lane, monkeypatch, caplog):
    chat = OwnChat(tmp_path / "home", lane)
    caplog.set_level(logging.DEBUG)
    for name in ("iron_jarvis", "ironjarvis"):
        caplog.set_level(logging.DEBUG, logger=name)
    world = World(monkeypatch)
    switch_on(chat.platform)
    _saved(chat)
    events: list = []
    bus = chat.platform.event_bus
    publish = bus.publish

    async def heard(type, payload=None, session_id=None):
        events.append((str(type), payload))
        return await publish(type, payload, session_id)

    monkeypatch.setattr(bus, "publish", heard)

    calls = []
    for ask in ASKS[:8]:
        calls.append(chat.say(ask))
        _save(chat)       # the page saves the chat after every reply...
        world.move()      # ...and a minute passes, an agent works, a note is written
    # Control: what Iron Jarvis would say about itself DID move under the chat.
    assert len(set(world.real_index)) > 1, "control: the saves moved a live figure in the memory index"
    assert any("Past conversations" in text for text in world.real_index)
    first = calls[0]
    assert "(busy, 1% over 1 runs)" in first["system"] and "note number 1" in first["system"]
    for n, (before, call) in enumerate(zip(calls, calls[1:]), start=2):
        # The instructions are the bytes the reply before was sent: the standing
        # text is the one the chat was first sent, not the minute's own.
        assert call["system"] == before["system"], f"reply {n}: the instructions changed under the chat"
        assert f"over {n} runs" not in call["system"] and f"note number {n}" not in call["system"]
        assert call["wire"].startswith(before["wire"]), f"reply {n} is not reply {n - 1} plus more"
        assert call["reused"] == before["tokens"] - 1 and call["reused"] > 0.5 * call["tokens"], f"reply {n}"
    record = chat.record()
    assert (record.notes_tried, record.notes_hits) == (7, 7), "seven later replies, seven reused"

    # A BREAK refreshes it: this message's words arm the file readers, so the
    # request cannot continue anyway, and the standing text is today's.
    changed = chat.say(TOOLS_ASK)
    _save(chat)
    assert changed["tools"] != calls[-1]["tools"] and changed["reused"] == 0
    assert f"(busy, {world.n}% over {world.n} runs)" in changed["system"], "the new figure did not appear"
    assert f"note number {world.n}" in changed["system"] and "over 1 runs" not in changed["system"]
    fresh = world.n
    world.move()
    # ...and from there the chat continues on THAT text.
    after = chat.say(ASKS[8])
    assert after["system"] == changed["system"] and after["wire"].startswith(changed["wire"])
    assert f"over {fresh} runs" in after["system"] and after["reused"] > 0.5 * after["tokens"]

    # What is held of it is in memory only, and goes with the chat.
    held = chat.store.get(chat.thread)
    assert ROSTER_MARK in held.standing[0] and "# Tools" in held.standing[1]
    assert held.tools == tuple(after["names"]) and held.tip == len(after["messages"]) - 1
    assert _held_anywhere(chat.platform.engine, ROSTER_MARK) == [], "the standing text is in the database"
    assert _held_anywhere(chat.platform.engine, ASKS[0][:20]), "control: the search reads the database (the saved chat)"
    assert _files_holding(tmp_path, ROSTER_MARK) == [], "the standing text is on disk"
    assert _files_holding(tmp_path, FILE_MARK), "control: the search reads the files"
    assert ROSTER_MARK not in caplog.text and "provider.routed" in caplog.text
    assert events and ROSTER_MARK not in json.dumps(events, default=str)
    assert chat.client.delete(f"/chat/threads/{chat.thread}").status_code == 200
    assert chat.store.get(chat.thread) is None


@pytest.mark.parametrize("lane", LANES)
def test_the_standing_text_is_fresh_whenever_the_chat_cannot_continue(tmp_path, lane, monkeypatch):
    chat = OwnChat(tmp_path / "home", lane)
    world = World(monkeypatch)
    switch_on(chat.platform)
    one = chat.say(ASKS[0])
    world.move()
    two = chat.say(ASKS[1])
    assert two["system"] == one["system"], "control: it continues on the text it was sent"
    world.move()
    # An EDITED message: the page sends the chat up to it again. The chain is
    # broken there, so the reply cannot continue and the text is today's.
    chat.history = chat.history[:2]
    edited = chat.say("question number 2, asked another way")
    assert f"over {world.n} runs" in edited["system"] and "over 1 runs" not in edited["system"]
    world.move()
    # A block that could NOT be held (a file's text came with the message):
    # the next reply sends that message as own words, so it cannot continue.
    chat.say("summarize the attached file please", attachments=["ledger.txt"])
    world.move()
    after = chat.say(ASKS[3], thread_files=[str(chat.ledger)])
    assert f"over {world.n} runs" in after["system"], "the text was not refreshed at a break"
    # A changed SETTING the Tools section follows: the text that follows the
    # tools is today's at once (it is never the stale one), and so is the rest.
    world.move()
    again = chat.say(ASKS[4], thread_files=[str(chat.ledger)])
    assert again["system"] == after["system"], "control: it continues again"
    world.move()
    strict = chat.say(ASKS[5], thread_files=[str(chat.ledger)], approval_mode="always_ask")
    if lane == "/chat/stream":   # only the lane that can show a card says the approval lines
        assert "STRICT APPROVAL" in strict["system"] and "STRICT APPROVAL" not in again["system"]
        assert f"over {world.n} runs" in strict["system"], "a changed setting is a break: the figures are today's"


# --------------------------------------------------------------------------- #
# 2. "What is filling this chat" adds up to the meter
# --------------------------------------------------------------------------- #
def _records(chat: OwnChat) -> list:
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import AgentRun

    with session_scope(chat.platform.engine) as db:
        rows = sorted((r for r in db.exec(select(AgentRun)).all()
                       if r.session_id == "chat" and r.thread_id == chat.thread and r.parts_json),
                      key=lambda r: r.created_at)
        return [json.loads(r.parts_json) for r in rows]


@pytest.mark.parametrize("lane", LANES)
def test_the_parts_of_what_is_filling_the_chat_add_up_to_its_meter(tmp_path, lane, monkeypatch):
    def run(home: Path, on: bool) -> "tuple[list, list, list, OwnChat]":
        chat = OwnChat(home, lane)
        if on:
            switch_on(chat.platform)
        _saved(chat)
        calls, gauges = [], []
        for ask in ASKS[:8]:
            calls.append(chat.say(ask))
            gauges.append(chat.context())
            _save(chat)
        return calls, gauges, _records(chat), chat

    calls, gauges, records, chat = run(tmp_path / "a", True)
    with monkeypatch.context() as m:
        m.setattr(ProviderManager, "note_reply_reuse", lambda self, *a, **kw: "")
        _c, usual_gauges, usual_records, _chat = run(tmp_path / "b", False)
    assert len(records) == len(usual_records) == 8
    for n, (call, gauge, record, usual) in enumerate(zip(calls, gauges, records, usual_records), start=1):
        again = [content[len(P.own_words(content)):] for _r, content in call["messages"][:-1]]
        held = sum(estimate_tokens(block) for block in again if block)
        assert (held > 0) is (n > 1), f"reply {n}"
        # The parts add up to what the record says is used, and that is the meter's own number.
        assert sum(record["parts"].values()) == record["used"] == gauge["tokens"], f"reply {n}: {record} vs {gauge}"
        assert record["percent"] == gauge["percent"]
        # What is sent again is counted under what Iron Jarvis remembered, nowhere else.
        assert record["parts"]["memory"] - usual["parts"]["memory"] == held, f"reply {n}"
        for part in set(record["parts"]) | set(usual["parts"]):
            if part not in ("memory", "messages"):
                assert record["parts"].get(part) == usual["parts"].get(part), (n, part)
    assert records[-1]["used"] > usual_records[-1]["used"] + 400, "control: the kept chat is the larger one"
    # The page reads the same record: what is sent again shows under a part it already names.
    filling = chat.client.get(f"/chat/threads/{chat.thread}/filling")
    assert filling.status_code == 200, filling.text[:300]
    assert "What Iron Jarvis remembered" in json.dumps(filling.json())


# --------------------------------------------------------------------------- #
# 3 and 5: what is never held, through a lane
# --------------------------------------------------------------------------- #
SKILL_MARK = "ZQXSKILLTEXT"


@pytest.mark.parametrize("lane", LANES)
def test_a_block_that_names_a_skill_the_message_fits_is_never_held(tmp_path, lane, monkeypatch):
    """The lines that offer a skill carry the skill's own description: text
    from a skill file, not the app's own words."""
    from iron_jarvis.skills import offer

    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    monkeypatch.setattr(
        offer, "fitting_skills",
        lambda registry, text, home=None, k=3: [SimpleNamespace(name="ledger-check")] if "ledger check" in text else [],
    )
    monkeypatch.setattr(
        chat_turn, "skills_offer_block",
        lambda platform, names, armed: f"# Skills that may fit\n- ledger-check: {SKILL_MARK} check the ledger line by line"
        if names and "skill_load" in set(armed) else "",
    )
    first = chat.say(ASKS[0])
    fits = chat.say("please run the ledger check on this month")
    assert "skill_load" in fits["names"] and SKILL_MARK in once_of(fits), "control: the skill was offered beside the message"
    third = chat.say(ASKS[2])
    assert user_at(third, 1) == ASKS[0] + once_of(first)
    assert user_at(third, 2) == "please run the ledger check on this month", "a skill's description was held and sent again"
    assert SKILL_MARK not in whole(third)
    assert sorted(chat.store.get(chat.thread).blocks) == [0, 4]
    assert SKILL_MARK not in json.dumps(sorted(chat.store.get(chat.thread).blocks.items()))


@pytest.mark.parametrize("lane", LANES)
def test_a_block_beside_a_message_that_was_cut_to_fit_is_never_held(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    chat.platform.config.model_context_windows = {MODEL: 4_500}
    chat.platform.config.context_compaction = {"enabled": False}
    switch_on(chat.platform)
    chat.say(ASKS[0])
    long = "a very long message about the ledger " * 600
    cut = chat.say(long)
    assert chat.context()["clipped"] is True, "control: the message was cut to fit"
    newest = cut["messages"][-1][1]
    assert once_of(cut) and len(P.own_words(newest)) < 12_000, "control: its block rode beside what was left of it"
    held = chat.store.get(chat.thread)
    assert held is not None and 2 not in held.blocks, "the block beside a cut message was held"


OUTSIDE_MARK = "ZQXFROMOUTSIDE"


def _with_a_page(chat: OwnChat, monkeypatch) -> dict:
    return {"page_context": {"title": "Settings", "path": "/settings", "text": f"{OUTSIDE_MARK} the page's own words"}}


def _with_a_pointed_to_chat(chat: OwnChat, monkeypatch) -> dict:
    other = chat.client.put("/chat/threads/new", json={"title": "Other", "messages": [
        {"role": "user", "content": f"{OUTSIDE_MARK} what was the budget?"},
        {"role": "assistant", "content": "It was 41,200."},
    ]})
    assert other.status_code == 200, other.text[:300]
    return {"thread_refs": [other.json()["id"]]}


def _with_an_apps_resource(chat: OwnChat, monkeypatch) -> dict:
    from iron_jarvis.mcp import tools as mcp_tools
    from iron_jarvis.mcp.client import MCPClient
    from tests.test_mcp_chat_lane_v1324 import PACK, FakePack

    client = MCPClient(FakePack(resources={"file:///notes.txt": f"{OUTSIDE_MARK} an app's own file"}), PACK)
    monkeypatch.setattr(mcp_tools, "live_client", lambda n: client if n == PACK else None)
    monkeypatch.setattr(mcp_tools, "live_clients", lambda: {PACK: client})
    return {"resources": [{"pack": PACK, "uri": "file:///notes.txt", "name": "notes"}]}


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("what", (_with_a_page, _with_a_pointed_to_chat, _with_an_apps_resource),
                         ids=("the page", "a pointed-to chat", "an app's resource"))
def test_a_block_with_the_page_a_pointed_to_chat_or_an_apps_resource_is_never_held(tmp_path, lane, what, monkeypatch):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    first = chat.say(ASKS[0])
    second = chat.say(ASKS[1], **what(chat, monkeypatch))
    assert OUTSIDE_MARK in once_of(second), "control: it rode beside its message"
    third = chat.say(ASKS[2])
    assert user_at(third, 1) == ASKS[0] + once_of(first), "control: a plain block is held"
    assert user_at(third, 2) == ASKS[1], "it was held and sent again"
    assert OUTSIDE_MARK not in whole(third)
    held = chat.store.get(chat.thread)
    assert sorted(held.blocks) == [0, 4] and OUTSIDE_MARK not in json.dumps(sorted(held.blocks.items()))


# --------------------------------------------------------------------------- #
# 6. what the chat holds is what was really sent, to the server that answered
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_a_request_cut_to_fit_after_a_refusal_holds_nothing(tmp_path, lane):
    """The server refuses a request as too long; it is cut and sent once
    more. What went out is no longer what was planned, so nothing of it is
    written down as sent: the chat's blocks go, and the chain starts again."""
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    for ask in ASKS[:3]:
        chat.say(ask)
    assert len(chat.store.get(chat.thread).blocks) == 3
    chat.server.fails_once = RuntimeError("This model's maximum context length is 2400 tokens.")
    before = len(chat.seen)
    chat.say(ASKS[3])
    sent = chat.seen[before]
    assert len(sent["messages"]) < 7, "control: the request was cut before it was sent again"
    assert chat.store.get(chat.thread) is None, "a request that was cut was written down as sent"
    # (Control: an ordinary reply writes what it was sent.)
    chat.say(ASKS[4])
    assert chat.store.get(chat.thread) is not None


@pytest.mark.parametrize("lane", LANES)
def test_an_answer_from_the_same_provider_and_model_at_another_address_holds_nothing(tmp_path, lane):
    """The provider is re-pointed while the reply is being answered: the
    request was built for the server at the old address, and what answers
    under that name afterwards is another machine."""
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    chat.say(ASKS[0])
    chat.say(ASKS[1])
    assert len(chat.store.get(chat.thread).blocks) == 2
    chat.server.on_call = lambda: chat.point("http://127.0.0.1:9/elsewhere")
    chat.say(ASKS[2])
    assert chat.server_id()[2].endswith("elsewhere/v1/chat/completions") or "elsewhere" in chat.server_id()[2]
    assert chat.store.get(chat.thread) is None, "the blocks were written down as sent to the server at the new address"


def test_a_coding_sessions_reply_in_the_chat_drops_what_the_chat_holds(tmp_path):
    from iron_jarvis.daemon.schemas import ChatBody

    chat = OwnChat(tmp_path / "home", "/chat")
    switch_on(chat.platform)
    chat.say(ASKS[0])
    chat.say(ASKS[1])
    assert chat.store.get(chat.thread) is not None
    d = SimpleNamespace(platform=chat.platform)
    body = ChatBody(messages=[*chat.history, {"role": "user", "content": "fix the test"}], thread_id=chat.thread)

    async def coding_reply(round_index: int):
        turn = await chat_prefix.begin(d, body, harness="auto")
        assert turn.active is False and turn.plain is False
        # Every method hands back what it was given, as before...
        assert await turn.place(d, body, system="S", tail="T", plan=None, msgs=[], images=None, tool_specs=[],
                                provider="ollama", model=MODEL, ctx_messages=None) == ("ST", [], None)
        assert await turn.held_beside(d, body, "ollama", MODEL) is None
        # ...and the lane tells it the reply's calls, like any reply's.
        await turn.sent(d, body, round_index=round_index, provider="ollama", model=MODEL,
                        usage={"input_tokens": 5_000, "cache_read_input_tokens": 0})

    asyncio.run(coding_reply(1))
    assert chat.store.get(chat.thread) is not None, "only the reply's first call decides"
    before = chat.record().notes_tried
    asyncio.run(coding_reply(0))
    assert chat.store.get(chat.thread) is None
    assert chat.record().notes_tried == before, "a coding session's reply is not a plain chat reply: it is not judged"
    # The plain chat starts its chain again afterwards.
    third = chat.say(ASKS[2])
    assert blocks_in(third) == [len(third["messages"]) - 1] and BLOCK_MARK in once_of(third)


# --------------------------------------------------------------------------- #
# round 4: who can take work is never left untrue
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_an_agent_that_is_deleted_added_or_paused_refreshes_the_roster_at_once(tmp_path, lane, monkeypatch):
    """A continued chat keeps the standing text it was sent, but WHO can take
    work is something the model acts on: an agent deleted on the Agents page
    must not be offered ten replies later. When the names the roster lists,
    or their paused / offline marks, change, the text is worked out afresh
    (one missed reuse) and the chat continues on the new one. A busy word, a
    track record, a note title or a count moving does not do that."""
    chat = OwnChat(tmp_path / "home", lane)
    world = World(monkeypatch, agents=("helper", "clerk"))
    switch_on(chat.platform)
    _saved(chat)

    def reply(n: int) -> dict:
        call = chat.say(ASKS[n])
        _save(chat)
        world.move()
        return call

    steady = [reply(n) for n in range(4)]
    for before, call in zip(steady, steady[1:]):
        assert call["system"] == before["system"] and call["reused"] > 0.5 * call["tokens"]
        assert "- clerk (busy, 1% over 1 runs)" in call["system"], "control: figures alone do not refresh it"
    # The agent is deleted. The very next reply no longer names it.
    world.agents.remove("clerk")
    at = world.n
    gone = reply(4)
    assert "clerk" not in gone["system"], "a deleted agent is still offered"
    assert gone["reused"] == 0, "control: the fresh text is one missed reuse"
    assert f"- helper (busy, {at}% over {at} runs)" in gone["system"], "the rest of it is today's too"
    for n in range(5, 15):          # ...and ten replies later it is still not there
        call = reply(n)
        assert call["system"] == gone["system"] and "clerk" not in call["system"]
        assert call["reused"] > 0.5 * call["tokens"], f"reply {n + 1}: the chat stopped continuing"
    # A new agent appears at once; a paused one says so at once.
    world.agents.append("auditor")
    added = reply(15)
    assert "- auditor (busy" in added["system"] and added["reused"] == 0
    world.paused.add("helper")
    paused = reply(16)
    assert "- helper (paused)" in paused["system"] and "- helper (busy" not in paused["system"]
    after = reply(17)
    assert after["system"] == paused["system"] and after["reused"] > 0.5 * after["tokens"]


# --------------------------------------------------------------------------- #
# round 4: only a reply built in the kept form is judged
# --------------------------------------------------------------------------- #
async def test_a_panes_replies_are_not_held_against_the_server(tmp_path):
    """The browser sidebar's replies are built in the usual form. On a
    server that reuses only a whole repeated request they reuse nothing, by
    design; that says nothing about whether keeping pays, and twelve of them
    must not switch the mode off for ordinary chats."""
    from iron_jarvis.browser.panel import browser_tool_ceiling
    from iron_jarvis.daemon.routes import chat as chat_routes
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.personas.builtins import BUILTIN_PERSONAS

    chat = OwnChat(tmp_path / "home", "/chat/stream", kind="forgetful")
    switch_on(chat.platform)
    ceiling = browser_tool_ceiling(chat.platform)
    history: list = []
    for n, ask in enumerate(ASKS[:14], start=1):
        history.append({"role": "user", "content": ask})
        body = ChatBody(messages=list(history), auto_tools=True, thread_id="t-pane", provider="ollama", model=MODEL)
        before = len(chat.seen)
        gen = await chat_routes.stream_chat_turn(
            chat.platform, BUILTIN_PERSONAS, body, tool_ceiling=ceiling, arm_family=ceiling)
        async for _ in gen:
            pass
        assert chat.seen[before]["reused"] == 0 and P.BLOCK_NOTE in chat.seen[before]["system"], f"reply {n}"
        history.append({"role": "assistant", "content": f"Answer number {before + 1}."})
    record = chat.record()
    assert record.notes_kept and (record.notes_tried, record.notes_hits) == (0, 0), "a pane's replies were judged"
    assert chat.platform.providers.keeps_notes("ollama", MODEL) is True


@pytest.mark.parametrize("lane", LANES)
def test_a_chat_whose_blocks_can_never_be_held_is_not_held_against_the_server(tmp_path, lane, monkeypatch):
    """Every message of this chat carries material from outside this PC's own
    memory, so by the app's OWN rule no block of it is held and no reply can
    continue. Thirteen such replies must not switch the mode off for every
    other chat. (The other side is pinned in tests/test_keep_notes_lanes.py:
    a chat that IS held and still reuses nothing switches it off after 12.)"""
    from iron_jarvis.daemon.chat_prompt import ChatPrompt

    chat = OwnChat(tmp_path / "home", lane, kind="forgetful")
    switch_on(chat.platform)
    with monkeypatch.context() as m:
        m.setattr(ChatPrompt, "outside", property(lambda self: True))
        calls = [chat.say(ask) for ask in ASKS[:14]]
    assert all(P.KEPT_NOTE in c["system"] for c in calls), "control: each was built in the kept form"
    record = chat.record()
    # Reply 2 follows a first reply whose block was withheld, like all the rest: none is judged.
    assert record.notes_kept and (record.notes_tried, record.notes_hits) == (0, 0), record
    # A reply that IS held and misses counts as ever: the first after the rule
    # no longer applies still follows a withheld block (not judged), the next ones count.
    chat.say(ASKS[14])
    assert chat.record().notes_tried == 0
    chat.say(ASKS[15])
    chat.say(ASKS[16])
    assert (chat.record().notes_tried, chat.record().notes_hits) == (2, 0)


def test_what_makes_a_reply_one_that_is_judged():
    from iron_jarvis.daemon import chat_notes

    def turn(**kw):
        t = chat_prefix.StableTurn(active=True, thread="t", **kw)
        t._keeps = True
        return t

    server = ("ollama", MODEL, "http://127.0.0.1:9")
    assert turn()._judged() is True, "a kept-form reply with nothing held before it counts (a miss as it was)"
    held = turn()
    held._prior = chat_notes.ChatNotes(server, {4: ("d", "block")}, ("", ""), (), 4)
    assert held._judged() is True
    # The message before it could not be held by the app's own rule: not judged.
    withheld = turn()
    withheld._prior = chat_notes.ChatNotes(server, {2: ("d", "block")}, ("", ""), (), 4)
    assert withheld._judged() is False
    # Built in the usual form (a pane, low trust, no chat id, the mode off): not judged.
    usual = chat_prefix.StableTurn(active=True, thread="t")
    assert usual._keeps is False and usual._judged() is False


# --------------------------------------------------------------------------- #
# round 4: a chat past its ceiling is closed, not trimmed
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_a_chat_that_passes_its_ceiling_holds_nothing_more_and_goes_on_in_the_usual_form(tmp_path, lane, monkeypatch):
    from iron_jarvis.daemon import chat_notes

    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    _saved(chat)
    _one, two = chat.say(ASKS[0]), chat.say(ASKS[1])
    assert len(blocks_in(two)) == 2 and two["reused"] > 0
    # The ceiling sits just above what the chat holds now: the next reply passes it.
    monkeypatch.setattr(chat_notes, "MAX_CHAT_CHARS", chat.store.chars(chat.thread) + 10)
    three = chat.say(ASKS[2])
    assert len(blocks_in(three)) == 3 and three["reused"] > 0, "control: the reply that passes it is still sent whole"
    assert chat.store.is_full(chat.thread) and chat.store.chars(chat.thread) == 0
    assert chat.store.get(chat.thread).blocks == {} and chat.store.get(chat.thread).standing == ("", "")
    # From here on the chat is an ordinary one: the usual form, nothing held, nothing judged.
    for n in (3, 4, 5):
        call = chat.say(ASKS[n])
        assert blocks_in(call) == [len(call["messages"]) - 1], f"reply {n + 1}"
        assert P.BLOCK_NOTE in call["system"] and P.KEPT_NOTE not in call["system"]
        assert all(mark == (0, None) for mark in call["marks"])
        assert chat.store.is_full(chat.thread), "the chat was opened again"
    record = chat.record()
    assert record.notes_kept and (record.notes_tried, record.notes_hits) == (2, 2), "its later replies were judged"
    # Deleting the chat forgets that it was closed.
    closed = chat.thread
    assert chat.client.delete(f"/chat/threads/{closed}").status_code == 200
    assert chat.store.get(closed) is None and not chat.store.is_full(closed)
    # Another chat on the same server is kept in place as ever.
    chat.thread, chat.history = "t-other", []
    chat.say(ASKS[0])
    assert len(blocks_in(chat.say(ASKS[1]))) == 2


# --------------------------------------------------------------------------- #
# round 4: the two flags that had no test of their own
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_a_request_cut_to_fit_before_it_is_sent_holds_nothing(tmp_path, lane, monkeypatch):
    """The fit made for each model call leaves a message out before the
    request goes (no refusal involved). What went out is not what was
    planned, so nothing of it is written down as sent."""
    from iron_jarvis.daemon.routes import chat as chat_routes

    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    for ask in ASKS[:3]:
        chat.say(ask)
    assert len(chat.store.get(chat.thread).blocks) == 3

    def fit(d, msgs, system, provider, model, *, head, tools=None):
        return (list(msgs)[2:] if len(msgs) > 4 else msgs), system

    with monkeypatch.context() as m:
        m.setattr(chat_turn, "_fit_turn_transcript", fit)
        m.setattr(chat_routes, "_fit_turn_transcript", fit)
        cut = chat.say(ASKS[3])
    assert len(cut["messages"]) == 5, "control: the request went out two messages short"
    assert chat.store.get(chat.thread) is None, "a request that was cut was written down as sent"
    chat.say(ASKS[4])
    assert chat.store.get(chat.thread) is not None, "control: an ordinary reply writes what it was sent"


@pytest.mark.parametrize("lane", LANES)
def test_a_reply_sent_the_old_way_after_a_failed_placing_holds_nothing(tmp_path, lane, monkeypatch):
    import iron_jarvis.context as context

    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    chat.say(ASKS[0])
    chat.say(ASKS[1])
    assert len(chat.store.get(chat.thread).blocks) == 2
    real = context.plan_history

    def no_riders(messages, **kw):
        if "riders" in kw:
            raise RuntimeError("the planner broke")
        return real(messages, **kw)

    with monkeypatch.context() as m:
        m.setattr(context, "plan_history", no_riders)
        old_way = chat.say(ASKS[2])
    assert blocks_in(old_way) == [] and BLOCK_MARK in old_way["system"], "control: it rode in the instructions"
    assert P.KEPT_NOTE not in old_way["system"]
    assert chat.store.get(chat.thread) is None, "a reply sent the old way was written down as a kept one"
    assert chat.record().notes_tried == 1, "it was built in no kept form: it is not judged (reply 2 was)"
