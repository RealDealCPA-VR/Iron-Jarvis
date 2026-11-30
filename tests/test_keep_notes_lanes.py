"""Keeping a chat's once-only blocks in place (v1.630.0), through BOTH chat lanes.

A model server of the user's own that keeps only its most recent request
reuses a request only when the request before it is repeated WHOLE with more
added. Release 7 takes the once-only block away from a message on the next
reply, so such a server reads the whole chat again every time. From the
server's own reuse counts alone, Iron Jarvis starts sending each earlier
message with the exact block it was first sent with, so each request is the
one before it plus more; for every other server, and until then, a request
is the one it always was.

While that is on, a block is SLIM: it holds only what belongs to its one
message (the date and what this PC's own memory recalled for it). What the
app says that does not follow the message's words (what it can remember, who
can take the work, the Tools section, the conversation's files by name) is
sent once a request, in the instructions.

Through the real app, the real lanes, the real router and the real registry.
Only the model server is a stand-in (``tests/_keep_notes.Server``: it judges
reuse by its own reading of what it was sent), the date and the 30-day clock
are injected. Nothing here sleeps and nothing is called over a network.
"""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

from iron_jarvis.context import prefix as P
from iron_jarvis.context.budget import estimate_tokens
from iron_jarvis.daemon import chat_notes, chat_prefix, chat_turn
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.envelope import outcomes as O
from iron_jarvis.providers.adapters.base import ProviderError
from iron_jarvis.providers.manager import ProviderManager
from tests._keep_notes import (
    ADDRESS, BLOCK_MARK, MODEL, OTHER, SECOND, STANDING_HEADS, OwnChat, blocks_in, home_free,
    switch_on, user_at, whole,
)
from tests.test_intel_07_stable_prefix import (  # noqa: F401 — _the_date pins the date here too
    DATE_LINE, FILE_MARK, LANES, _held_anywhere, _the_date, once_of,
)

ASKS = tuple(f"question number {i}: what about item {i} on the list?" for i in range(1, 21))
FILES_HEAD = "## Files in this conversation"


@pytest.fixture(autouse=True)
def _the_clock(monkeypatch):
    monkeypatch.setattr(O, "now", lambda: datetime(2031, 2, 3, 9, 30, tzinfo=timezone.utc))


def _never_switching(monkeypatch) -> None:
    """A control: the model's counts are never recorded, so its blocks are
    sent once for ever, as on every release before this one."""
    monkeypatch.setattr(ProviderManager, "note_reply_reuse", lambda self, *a, **kw: "")


def _same_request(a: dict, b: dict, *homes: Path) -> bool:
    return (
        home_free(a["system"], *homes) == home_free(b["system"], *homes)
        and a["tools"] == b["tools"]
        and [(r, home_free(c, *homes)) for r, c in a["messages"]]
        == [(r, home_free(c, *homes)) for r, c in b["messages"]]
    )


# --------------------------------------------------------------------------- #
# (a) it switches itself on, and from then on a request is the one before plus more
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_a_server_that_reuses_nothing_gets_each_request_as_the_one_before_plus_more(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    pm = chat.platform.providers
    calls = []
    for n, ask in enumerate(ASKS[:5], start=1):
        calls.append(chat.say(ask))
        # Reply 1 is no later reply; replies 2 to 5 are the four misses.
        assert pm.keeps_notes("ollama", MODEL) is (n >= 5), f"after reply {n}"
    assert [c["reused"] for c in calls] == [0] * 5, "control: the server reused nothing of any reply"
    # Until then every earlier message went as the person's own words, once.
    for n, call in enumerate(calls, start=1):
        assert blocks_in(call) == [len(call["messages"]) - 1], f"reply {n}"
        assert P.BLOCK_NOTE in call["system"] and P.KEPT_NOTE not in call["system"]
        assert [user_at(call, k) for k in range(1, n)] == list(ASKS[: n - 1])

    # The first reply after: nothing was held before it, so only its own block rides.
    sixth = chat.say(ASKS[5])
    assert blocks_in(sixth) == [len(sixth["messages"]) - 1]
    assert P.KEPT_NOTE in sixth["system"] and P.BLOCK_NOTE not in sixth["system"]
    before = sixth
    for n in range(7, 11):
        call = chat.say(ASKS[n - 1])
        # The whole request before leads this one, and the server says so.
        assert call["wire"].startswith(before["wire"]), f"reply {n} is not reply {n - 1} plus more"
        assert call["reused"] == before["tokens"] - 1 and call["reused"] > 0.5 * call["tokens"]
        # Each earlier message kept the exact block it was first sent with.
        assert user_at(call, n - 1) == user_at(before, n - 1) == ASKS[n - 2] + once_of(before)
        assert BLOCK_MARK in once_of(before)
        # With the same tool list the instructions are the same text, reply after reply.
        assert call["system"] == before["system"] and call["tools"] == before["tools"]
        before = call
    # Blocks ride beside messages 6 to 10 and no other; messages 1 to 5 are own words.
    assert blocks_in(before) == [2 * k - 2 for k in range(6, 11)]
    assert [user_at(before, k) for k in range(1, 6)] == list(ASKS[:5])
    # Every later reply was judged as what it was: reply 6 a miss, 7 to 10 hits.
    record = chat.record()
    assert record.notes_kept and (record.notes_tried, record.notes_hits) == (5, 4)


# --------------------------------------------------------------------------- #
# (b) until then, and for every other server, the request is the one it always was
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("kind", ("shares", "silent", "one"))
def test_until_it_switches_and_for_other_servers_nothing_changes(tmp_path, lane, kind, monkeypatch):
    real = OwnChat(tmp_path / "a", lane, kind=kind)
    got = [real.say(ask) for ask in ASKS[:8]]
    with monkeypatch.context() as m:
        _never_switching(m)
        control = OwnChat(tmp_path / "b", lane, kind=kind)
        want = [control.say(ask) for ask in ASKS[:8]]
        assert control.platform.providers.keeps_notes("ollama", MODEL) is False
    homes = (tmp_path / "a", tmp_path / "b")
    same = [_same_request(a, b, *homes) for a, b in zip(got, want)]
    if kind == "one":
        # Byte for byte until it switched (after reply 5); then the form changes.
        assert same == [True] * 5 + [False] * 3, same
        assert real.platform.providers.keeps_notes("ollama", MODEL) is True
    else:
        assert same == [True] * 8, same
        assert real.platform.providers.keeps_notes("ollama", MODEL) is False
        assert real.store.get(real.thread) is None, "nothing is held"
    if kind == "shares":
        # A server that shares what replies begin with is doing well as it is.
        assert all(c["reused"] >= 0.2 * c["tokens"] for c in got[2:]), [c["reused"] for c in got]
    for call in want:
        assert blocks_in(call) == [len(call["messages"]) - 1] and P.BLOCK_NOTE in call["system"]
        assert all(mark == (0, None) for mark in call["marks"]), "a request in the usual form names no server"


def test_a_model_that_is_not_one_of_your_own_servers_is_never_noted_or_kept(tmp_path):
    """The demo model through the same lanes: no count is recorded for it,
    nothing is held, and its request names the block the way it always did."""
    from tests.test_intel_07_stable_prefix import Chat

    chat = Chat(tmp_path / "home", "/chat", thread="t-demo")
    calls = [chat.say(ask) for ask in ASKS[:6]]
    assert all(P.BLOCK_NOTE in c["system"] and P.KEPT_NOTE not in c["system"] for c in calls)
    assert all(blocks_in({"messages": c["messages"]}) == [len(c["messages"]) - 1] for c in calls)
    assert chat_notes.store_for(chat.app.state.platform.engine).get("t-demo") is None
    assert not list((Path(chat.app.state.platform.config.home) / "envelopes").glob("*.outcomes.json"))


# --------------------------------------------------------------------------- #
# a kept block is slim: only what belongs to its one message
# --------------------------------------------------------------------------- #
TOOL_ASKS = (
    "hello there, good morning",
    "list the files in this folder and read ledger.txt",
    "what does the second line say?",
    "thanks, that is all for now",
    "and one more question about the list",
)


@pytest.mark.parametrize("lane", LANES)
def test_a_kept_block_holds_only_what_belongs_to_its_message(tmp_path, lane, monkeypatch):
    chat = OwnChat(tmp_path / "a", lane)
    switch_on(chat.platform)
    got = [chat.say(ask) for ask in TOOL_ASKS]
    with monkeypatch.context() as m:
        _never_switching(m)
        control = OwnChat(tmp_path / "b", lane)
        want = [control.say(ask) for ask in TOOL_ASKS]
    homes = (tmp_path / "a", tmp_path / "b")
    for n, (kept, usual) in enumerate(zip(got, want), start=1):
        slim, full = once_of(kept), once_of(usual)
        heads = [h for h in STANDING_HEADS if h in full]
        assert len(heads) >= 2, f"reply {n}: control: the usual block carries the standing sections"
        # (A reply that holds no tool has no Tools section; from reply 2 on this chat holds the readers.)
        assert ("# Tools\n" in heads) is (n >= 2), f"reply {n}"
        for head in heads:
            # Said ONCE a request, in the instructions; never beside a message.
            assert head not in slim and head not in usual["system"], (n, head)
            assert kept["system"].count(head) == whole(kept).count(head) == 1, (n, head)
        # The model still gets every line it gets in the usual form.
        said = home_free(kept["system"] + slim, *homes)
        for line in home_free(full, *homes).splitlines():
            assert line in said, f"reply {n}: the kept form lost {line!r}"
        # What stays beside the message: the block's own lines, the date, what was found.
        assert slim.startswith("\n\n" + P.ONCE_TOP + "\n" + P.ONCE_HEAD + "\n" + DATE_LINE)
        assert slim.endswith("\n" + P.ONCE_BOTTOM) and P.FOUND_TOP in slim and BLOCK_MARK in slim
        assert len(slim) < 0.6 * len(full), (len(slim), len(full))
        # The instructions end the same way: the standing sections, then the one sentence.
        assert kept["system"].endswith(P.KEPT_NOTE) and usual["system"].endswith(P.BLOCK_NOTE)
        # ...and the same tools go with both forms.
        assert kept["tools"] == usual["tools"]
    # With the same tool list the instructions are identical from one reply to the next;
    # they change only where the tool list did (reply 2 armed the file readers).
    assert got[2]["tools"] == got[3]["tools"] == got[4]["tools"] != got[0]["tools"]
    assert got[2]["system"] == got[3]["system"] == got[4]["system"]
    assert got[1]["system"] != got[0]["system"] and got[1]["tools"] != got[0]["tools"]
    # A long chat does not repeat them beside every message.
    assert sum(len(once_of(c)) for c in got) < 0.6 * sum(len(once_of(c)) for c in want)


@pytest.mark.parametrize("lane", LANES)
def test_a_tools_brief_follows_the_tool_not_the_messages_words(tmp_path, lane, monkeypatch):
    """The brief that comes with a tool (here: how to keep a preference) is
    the same text whenever the tool is held. In the usual form it rides
    beside the message; in the kept form it is said once, in the
    instructions, and is not part of the block that is held."""
    ask = "remember that I prefer short answers"
    chat = OwnChat(tmp_path / "a", lane)
    switch_on(chat.platform)
    kept = [chat.say(ASKS[0]), chat.say(ask)][-1]
    with monkeypatch.context() as m:
        _never_switching(m)
        control = OwnChat(tmp_path / "b", lane)
        usual = [control.say(ASKS[0]), control.say(ask)][-1]
    brief = chat_turn.PREFERENCE_BLOCK
    assert "remember_preference" in kept["names"] and kept["tools"] == usual["tools"]
    assert brief in once_of(usual) and brief not in usual["system"], "control: the usual form says it beside the message"
    assert brief not in once_of(kept) and kept["system"].count(brief) == whole(kept).count(brief) == 1


# --------------------------------------------------------------------------- #
# (c) only the app's own lines and this PC's own memory recall are ever held
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_a_block_that_held_an_attached_file_is_not_held_and_the_chain_resumes(tmp_path, lane):
    """The page names the chat's files on every later message
    (``thread_files``). That section only NAMES them: it is no file's text,
    so the replies after the one the file came with are held again."""
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    first = chat.say(ASKS[0])
    with_file = chat.say("summarize the attached file please", attachments=["ledger.txt"])
    assert FILE_MARK in once_of(with_file), "control: the file's text rode beside its message"
    files = [str(chat.ledger)]
    third = chat.say(ASKS[2], thread_files=files)
    # Message 1 keeps its block; the message the file came with is own words only.
    assert user_at(third, 1) == ASKS[0] + once_of(first)
    assert user_at(third, 2) == "summarize the attached file please"
    assert FILE_MARK not in whole(third), "the file's text was sent again"
    # The file is still NAMED, once a request, in the instructions.
    assert third["system"].count(FILES_HEAD) == whole(third).count(FILES_HEAD) == 1
    assert str(chat.ledger) in third["system"] and FILES_HEAD not in once_of(third)
    # ONE missed reuse (message 2 lost its block), then the chain resumes and stays.
    assert third["reused"] == 0
    before = third
    for n in (4, 5, 6):
        call = chat.say(ASKS[n - 1], thread_files=files)
        assert user_at(call, n - 1) == ASKS[n - 2] + once_of(before), f"reply {n}: the block before was not held"
        assert call["wire"].startswith(before["wire"]) and call["reused"] > 0.5 * call["tokens"], f"reply {n}"
        before = call
    held = chat.store.get(chat.thread)
    assert sorted(held.blocks) == [0, 4, 6, 8, 10], "every block but the file's own is held"
    assert FILE_MARK not in json.dumps(sorted(held.blocks.items())), "the file's text is held"
    assert "ledger.txt" not in json.dumps(sorted(held.blocks.items())), "a held block names the file"


def _grounding_with(monkeypatch, change) -> None:
    """Both lanes' grounding, with *change* applied to what was gathered."""
    real = chat_turn._gather_grounding

    async def gathered(*a, **kw):
        out = await real(*a, **kw)
        change(out)
        return out

    monkeypatch.setattr(chat_turn, "_gather_grounding", gathered)
    monkeypatch.setattr(chat_routes, "_gather_grounding", gathered)


OUTSIDE_MARK = "ZQXOUTSIDE"
#: What can be found for a question besides this PC's own memory recall.
FOUND_ELSEWHERE = {
    "project knowledge": ("project_query", f"\n\nProject knowledge (reference):\n{OUTSIDE_MARK} a document's text"),
    "connected memory": ("connector", f"\n\n# From your connected memory\n{OUTSIDE_MARK} a note kept elsewhere"),
    "earlier work": ("work", f"\n\n# Earlier work on record\n{OUTSIDE_MARK} a file made last week"),
}


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("what", sorted(FOUND_ELSEWHERE))
def test_a_block_with_anything_found_besides_this_pcs_memory_recall_is_never_held(tmp_path, lane, what, monkeypatch):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    first = chat.say(ASKS[0])
    name, text = FOUND_ELSEWHERE[what]
    with monkeypatch.context() as m:
        _grounding_with(m, lambda g: setattr(g, name, text))
        second = chat.say(ASKS[1])
    assert OUTSIDE_MARK in once_of(second) and BLOCK_MARK in once_of(second), "control: it rode beside its message"
    third = chat.say(ASKS[2])
    assert user_at(third, 1) == ASKS[0] + once_of(first), "control: a plain recall is held"
    assert user_at(third, 2) == ASKS[1], f"{what} was held and sent again"
    assert OUTSIDE_MARK not in whole(third)
    assert sorted(chat.store.get(chat.thread).blocks) == [0, 4]
    assert OUTSIDE_MARK not in json.dumps(sorted(chat.store.get(chat.thread).blocks.items()))


class _RemoteBases:
    """A memory with a base that is not on this PC (the recall may ask it)."""

    def connectors(self):
        return [object()]


class _LocalBases:
    """A memory whose every base reads files on this PC."""

    def connectors(self):
        from iron_jarvis.ltm.base import MarkdownDirConnector

        return [MarkdownDirConnector.__new__(MarkdownDirConnector)]


@pytest.mark.parametrize("lane", LANES)
def test_a_recall_that_asked_a_memory_base_off_this_pc_is_never_held(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    chat.platform.fabric.__dict__["ltm"] = _LocalBases()
    first = chat.say(ASKS[0])
    chat.platform.fabric.__dict__["ltm"] = _RemoteBases()
    second = chat.say(ASKS[1])
    assert BLOCK_MARK in once_of(second), "control: what was recalled rode beside its message"
    chat.platform.fabric.__dict__["ltm"] = _LocalBases()
    third = chat.say(ASKS[2])
    assert user_at(third, 1) == ASKS[0] + once_of(first), "a recall from this PC's own bases is held"
    assert user_at(third, 2) == ASKS[1], "a recall that asked a base off this PC was held"
    assert sorted(chat.store.get(chat.thread).blocks) == [0, 4]


def test_every_part_that_can_bring_outside_material_says_so():
    from types import SimpleNamespace

    from iron_jarvis.daemon.chat_prompt import OUTSIDE_PARTS, ChatPrompt
    from iron_jarvis.daemon.schemas import ChatBody

    assert OUTSIDE_PARTS == {"page", "resources", "refs"}
    stable = chat_prefix.StableTurn(active=True, thread="t")
    body = ChatBody(messages=[{"role": "user", "content": "hello"}])

    def grounded(prompt, *, brain="", local=True, **found):
        g = chat_turn._Grounding()
        g.live_beside, g.fabric_local = True, local
        for name, text in found.items():
            setattr(g, name, text)
        prompt.grounding(g, SimpleNamespace(block=brain), body, None)

    def built(make) -> bool:
        prompt = ChatPrompt()
        make(prompt)
        return prompt.outside

    assert built(lambda p: None) is False
    # What was found: only a recall that asked this PC's own memory may be held.
    assert built(lambda p: grounded(p)) is False
    assert built(lambda p: grounded(p, fabric="\n\n# From memory\na note")) is False
    assert built(lambda p: grounded(p, fabric="\n\n# From memory\na note", local=False)) is True
    assert built(lambda p: grounded(p, local=False)) is False, "nothing was recalled: nothing came from elsewhere"
    assert built(lambda p: grounded(p, project_query="\n\nProject knowledge (reference):\ntext")) is True
    assert built(lambda p: grounded(p, connector="\n\n# From your connected memory\ntext")) is True
    assert built(lambda p: grounded(p, work="\n\n# Earlier work on record\ntext")) is True
    assert built(lambda p: grounded(p, brain="\n\n# Your memory profile\nits guide and notes")) is True
    assert built(lambda p: grounded(p, index="\n\n# What I can remember\n3 notes", apps="\n\n# Apps named\nx")) is False
    # What came with the message.
    named = chat_prefix.AttachBlock("\n\n## Files\n- a.txt", files="", once="\n\n## Files\n- a.txt",
                                    carried="\n\n## Files\n- a.txt")
    text = chat_prefix.AttachBlock("\n\n## a.txt\nwords", files="\n\n## a.txt\nwords", once="")
    assert built(lambda p: p.attachments(stable, named)) is False, "lines that only name files are the app's own"
    assert built(lambda p: p.attachments(stable, text)) is True
    assert built(lambda p: p.attachments(stable, "\nledger.txt: text")) is True, "cannot tell: it counts as text"
    assert built(lambda p: p.page("\n\n# The page\nwords")) is True
    assert built(lambda p: p.resources("\nan app's resource")) is True
    assert built(lambda p: p.refs("\n\n# A chat you pointed to\nwords")) is True
    # A part that was asked for and added nothing is no outside material.
    assert built(lambda p: (p.page(""), p.refs(""), p.resources(""))) is False


def test_the_section_that_only_names_the_chats_files_follows_no_messages_words():
    stable = chat_prefix.StableTurn(active=True, thread="t")
    carried = "\n\n## Files in this conversation (already given to you earlier)\n- a.txt"
    named = stable.attached(chat_prefix.AttachBlock(carried, files="", once=carried, carried=carried))
    assert named.of(P.STANDING_LAST) == chat_prefix.ATTACH_HEAD + carried and named.of(P.LAST, P.FOUND) == ""
    # In the usual block it rides exactly where it always did; in the kept form it is left out.
    usual = stable.attached(chat_prefix.AttachBlock(carried, files="", once=carried))
    assert P.once_block(named, lead="d") == P.once_block(usual, lead="d")
    assert FILES_HEAD not in P.once_block(named, lead="d", standing=False)
    assert P.standing_text(named) == chat_prefix.ATTACH_HEAD + carried
    # A file that came with THIS message keeps its own lines beside the message.
    own = "\n\n## Attached file: b.txt\nLIVE FILE"
    mixed = stable.attached(chat_prefix.AttachBlock(own + carried, files="", once=own + carried, carried=carried))
    assert mixed.of(P.LAST) == chat_prefix.ATTACH_HEAD + own + carried and mixed.of(P.STANDING_LAST) == ""


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("why", ("outside", "too long"))
def test_a_block_with_outside_material_or_over_the_ceiling_is_never_held(tmp_path, lane, why, monkeypatch):
    if why == "outside":
        from iron_jarvis.daemon.chat_prompt import ChatPrompt

        monkeypatch.setattr(ChatPrompt, "outside", property(lambda self: True))
    else:
        monkeypatch.setattr(chat_notes, "MAX_BLOCK_CHARS", 200)
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    calls = [chat.say(ask) for ask in ASKS[:3]]
    assert len(once_of(calls[0])) > 200
    for call in calls:
        assert blocks_in(call) == [len(call["messages"]) - 1]
    assert not chat.store.get(chat.thread).blocks


#: A one-pixel picture.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.mark.parametrize("lane", LANES)
def test_a_block_beside_a_message_with_a_picture_is_never_held(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    (chat.ledger.parent / "photo.png").write_bytes(PNG)
    first = chat.say(ASKS[0])
    seen = chat.say("what is in this picture?", attachments=["photo.png"])
    assert seen["pictures"] == 1, "control: the picture rode with its message"
    third = chat.say(ASKS[2])
    assert user_at(third, 1) == ASKS[0] + once_of(first)
    assert user_at(third, 2) == "what is in this picture?", "the block beside a picture was held"
    assert sorted(chat.store.get(chat.thread).blocks) == [0, 4]


# --------------------------------------------------------------------------- #
# (d) a block goes only to the model server that first got it
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_blocks_are_never_sent_to_another_model_than_the_one_that_first_got_them(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    switch_on(chat.platform, OTHER)
    first = chat.say(ASKS[0])
    second = chat.say(ASKS[1])
    assert len(blocks_in(second)) == 2, "control: message 1 kept its block for the first model"
    # The request names the ONE server its form is for (provider, model and
    # address), on each message with a block.
    server = chat.server_id()
    assert server[:2] == ("ollama", MODEL) and server[2].startswith(ADDRESS)
    assert second["marks"] == [(len(once_of(first)), server), (0, None), (0, server)]
    # The person picks another model: it gets every earlier message as own words.
    moved = chat.say(ASKS[2], model=OTHER)
    assert moved["model"] == OTHER and blocks_in(moved) == [len(moved["messages"]) - 1]
    assert [user_at(moved, 1), user_at(moved, 2)] == list(ASKS[:2])
    assert chat.store.get(chat.thread).server == chat.server_id(OTHER) != server
    # ...and back: what the first model was sent before is not sent again either.
    back = chat.say(ASKS[3])
    assert back["model"] == MODEL and blocks_in(back) == [len(back["messages"]) - 1]


@pytest.mark.parametrize("lane", LANES)
def test_a_reply_that_fails_over_takes_no_earlier_block_and_no_word_of_the_kept_form(tmp_path, lane):
    """The first server answers with an error and the reply is answered by
    the user's second model server instead (they chose that: the failover
    policy). The second server was never sent the earlier blocks, so it gets
    every earlier message as the person's own words and the sentence every
    other request has; and nothing stays held for the chat."""
    chat = OwnChat(tmp_path / "home", lane)
    cfg = chat.platform.config
    cfg.default_provider = "custom"
    cfg.local_primary_policy = "failover"
    cfg.strict_model_pin = False
    switch_on(chat.platform)
    chat.say(ASKS[0])
    second = chat.say(ASKS[1])
    assert len(blocks_in(second)) == 2 and P.KEPT_NOTE in second["system"], "control: the kept form"
    chat.server.fails = ProviderError("ollama API error 400: bad request", status_code=400)
    moved = chat.say(ASKS[2])
    assert (moved["provider"], moved["model"]) == ("custom", SECOND), "control: the second server answered"
    assert blocks_in(moved) == [len(moved["messages"]) - 1], "an earlier block went to another server"
    assert [user_at(moved, 1), user_at(moved, 2)] == list(ASKS[:2])
    assert P.KEPT_NOTE not in moved["system"] and moved["system"].count(P.BLOCK_NOTE) == 1
    assert all(mark == (0, None) for mark in moved["marks"])
    # What the expected server did not answer is not written down as sent to it.
    assert chat.store.get(chat.thread) is None
    chat.server.fails = None
    back = chat.say(ASKS[3])
    assert back["provider"] == "ollama" and blocks_in(back) == [len(back["messages"]) - 1]
    # The FIRST reply of a kept chat has no earlier block to strip; its
    # sentence follows the server that answers all the same.
    chat.thread, chat.history = "t-keep-fresh", []
    chat.server.fails = ProviderError("ollama API error 400: bad request", status_code=400)
    fresh = chat.say(ASKS[0])
    assert fresh["provider"] == "custom" and len(fresh["messages"]) == 1
    assert P.KEPT_NOTE not in fresh["system"] and fresh["system"].count(P.BLOCK_NOTE) == 1
    assert fresh["marks"] == [(0, None)]


@pytest.mark.parametrize("lane", LANES)
def test_the_same_provider_at_another_address_never_gets_the_old_blocks(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    chat.say(ASKS[0])
    assert len(blocks_in(chat.say(ASKS[1]))) == 2
    first_place = chat.server_id()
    assert chat.store.get(chat.thread).server == first_place
    chat.point("http://127.0.0.1:9/elsewhere")
    second_place = chat.server_id()
    assert second_place[:2] == first_place[:2] and "elsewhere" in second_place[2] and second_place != first_place
    moved = chat.say(ASKS[2])
    assert blocks_in(moved) == [len(moved["messages"]) - 1], "another machine was sent the first one's blocks"
    assert chat.store.get(chat.thread).server == second_place
    # From there the chat is held for the new address, like any chat.
    after = chat.say(ASKS[3])
    assert user_at(after, 3) == ASKS[2] + once_of(moved) and len(blocks_in(after)) == 2


@pytest.mark.parametrize("lane", LANES)
def test_the_sentence_and_the_blocks_follow_the_model_that_is_the_default_now(tmp_path, lane):
    """A chat that names no model goes to the provider's default. When that
    default changes, the reply follows it: the new model is not kept in
    place, so it gets the usual sentence AND no earlier block (never one
    without the other)."""
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    chat.say(ASKS[0], model="")
    second = chat.say(ASKS[1], model="")
    assert second["model"] == MODEL and len(blocks_in(second)) == 2 and P.KEPT_NOTE in second["system"]
    chat.platform.providers.register("ollama", lambda model=None: chat.server if model == MODEL else chat.other)
    moved = chat.say(ASKS[2], model="")
    assert moved["model"] == OTHER, "control: the provider's new default answered"
    assert blocks_in(moved) == [len(moved["messages"]) - 1]
    assert P.BLOCK_NOTE in moved["system"] and P.KEPT_NOTE not in moved["system"]
    # The whole request is the usual one: built for the model that is the
    # default NOW, never for the one the chat was held for before.
    assert all(head not in moved["system"] for head in STANDING_HEADS)
    assert any(head in once_of(moved) for head in STANDING_HEADS)
    assert all(mark == (0, None) for mark in moved["marks"])
    assert chat.store.get(chat.thread) is None


@pytest.mark.parametrize("lane", LANES)
def test_a_reply_by_a_model_that_is_not_your_own_drops_the_chats_blocks(tmp_path, lane):
    """One message of the chat answered by another kind of model (here the
    demo one): it gets the usual request, and the chat's blocks go, so the
    first server is not sent them again after something else came between."""
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    chat.say(ASKS[0])
    assert len(blocks_in(chat.say(ASKS[1]))) == 2 and chat.store.get(chat.thread) is not None
    before = len(chat.seen)
    r = chat.client.post(lane, json={
        "messages": [*chat.history, {"role": "user", "content": ASKS[2]}], "auto_tools": True,
        "thread_id": chat.thread, "provider": "mock",
    })
    assert r.status_code == 200 and len(chat.seen) == before, "control: the demo model answered, not the server"
    assert chat.store.get(chat.thread) is None
    back = chat.say(ASKS[2])
    assert blocks_in(back) == [len(back["messages"]) - 1]


# --------------------------------------------------------------------------- #
# (e) an edited or regenerated message drops the held blocks from there on
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_an_edited_or_regenerated_message_drops_the_blocks_from_there_on(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    one, two, three = (chat.say(ask) for ask in ASKS[:3])
    assert len(blocks_in(three)) == 3
    # The person edits message 2 and sends it again (the page drops what followed).
    chat.history = chat.history[:2]
    edited = chat.say("question number 2, asked another way")
    assert user_at(edited, 1) == ASKS[0] + once_of(one), "message 1 did not change: it keeps its block"
    again = chat.say(ASKS[3])
    assert user_at(again, 2) == "question number 2, asked another way" + once_of(edited)
    assert once_of(two) not in "".join(c for _r, c in again["messages"]), "the old block was sent again"
    # Regenerate: the same words sent again get the block of THIS sending.
    chat.history = chat.history[:4]
    regenerated = chat.say(ASKS[3])
    assert once_of(regenerated) != once_of(again)
    after = chat.say(ASKS[4])
    assert user_at(after, 3) == ASKS[3] + once_of(regenerated)
    assert once_of(again) not in "".join(c for _r, c in after["messages"])
    # A message changed in place, far back: nothing from there on is sent again.
    chat.history[0] = {"role": "user", "content": "question number 1, changed afterwards"}
    changed = chat.say(ASKS[5])
    assert blocks_in(changed) == [len(changed["messages"]) - 1]
    assert user_at(changed, 1) == "question number 1, changed afterwards"


# --------------------------------------------------------------------------- #
# (f) the tool list: a reader the chat holds never leaves; arming is unchanged
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_the_tool_list_does_not_shrink_while_on_and_arming_is_what_it_was(tmp_path, lane, monkeypatch):
    chat = OwnChat(tmp_path / "a", lane)
    switch_on(chat.platform)
    calls = [chat.say(ask) for ask in TOOL_ASKS]
    assert "read_file" in calls[1]["names"] and "read_file" not in calls[0]["names"]
    for a, b in zip(calls[1:], calls[2:]):
        # The list of the reply before leads the next one's: same tools, same order, same JSON.
        assert b["tools"][: len(a["tools"])] == a["tools"], (a["names"], b["names"])
        assert b["wire"].startswith(a["wire"]) and b["reused"] > 0.5 * b["tokens"]
    # The reply whose list grew is not the one before plus more. It counts as the miss it was.
    assert calls[1]["reused"] == 0
    record = chat.record()
    assert (record.notes_tried, record.notes_hits) == (4, 3), "every later reply counts as what it was"
    # Nothing about WHICH tools a reply holds changed: the same chat with the
    # blocks sent once holds the same tools, reply for reply.
    with monkeypatch.context() as m:
        _never_switching(m)
        control = OwnChat(tmp_path / "b", lane)
        want = [control.say(ask) for ask in TOOL_ASKS]
    assert [c["tools"] for c in calls] == [c["tools"] for c in want]


@pytest.mark.parametrize("lane", LANES)
def test_a_tool_that_may_not_stay_still_leaves_and_those_replies_count_as_misses(tmp_path, lane):
    """A memory search is armed by the words of a message and never stays
    (it can ask a memory base that is not on this PC). Keeping the blocks in
    place does not change that: the reply it joins and the reply it leaves
    are each a miss, and each counts."""
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    asks = (ASKS[0], "search my memory for what we said about the bakery", ASKS[2], ASKS[3])
    calls = [chat.say(ask) for ask in asks]
    assert "recall" in calls[1]["names"], calls[1]["names"]
    assert "recall" not in calls[2]["names"], "a memory search stayed without its words"
    assert [c["reused"] > 0 for c in calls] == [False, False, False, True]
    assert (chat.record().notes_tried, chat.record().notes_hits) == (3, 1)


@pytest.mark.parametrize("lane", LANES)
def test_only_the_first_call_of_a_reply_is_noted_not_its_tool_rounds(tmp_path, lane):
    """A reply that calls a tool asks the server twice. The second request IS
    the first plus more, so the server reuses it; that says nothing about
    reuse from one reply to the next, and it is not counted."""
    chat = OwnChat(tmp_path / "home", lane)
    chat.server.calls_a_tool = "list_files"
    pm = chat.platform.providers
    ask = "list the files in this folder please, number {}"
    for n in range(1, 6):
        before = len(chat.seen)
        first = chat.say(ask.format(n))
        rounds = chat.seen[before:]
        assert len(rounds) == 2 and rounds[1]["messages"][-1][0] == "tool", "control: a tool round ran"
        assert first["reused"] == 0 and rounds[1]["reused"] > 0.5 * rounds[1]["tokens"]
        # Replies 2 to 5 are four misses running: a counted second round would have ended the run.
        assert pm.keeps_notes("ollama", MODEL) is (n >= 5), f"after reply {n}"
    # While kept: one judged reply a reply, whatever its rounds reused; and what the
    # chat holds is what the FIRST call was sent (the second writes nothing).
    for n in (6, 7, 8):
        chat.say(ask.format(n))
    record = chat.record()
    assert (record.notes_tried, record.notes_hits) == (3, 0), "a reply after a tool round is the miss it was"
    assert sorted(chat.store.get(chat.thread).blocks) == [10, 12, 14]


# --------------------------------------------------------------------------- #
# (g) it switches itself off when keeping does not pay
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_twelve_later_replies_with_too_few_hits_send_the_blocks_once_again(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane, kind="forgetful")
    switch_on(chat.platform)
    pm = chat.platform.providers
    calls = [chat.say(ASKS[0])]
    for n in range(2, 14):
        assert pm.keeps_notes("ollama", MODEL) is True, f"before reply {n}"
        calls.append(chat.say(ASKS[n - 1]))
        assert calls[-1]["wire"].startswith(calls[-2]["wire"]), "control: it really was the one before plus more"
    # Twelve later replies, none reused: back to sending the blocks once.
    assert pm.keeps_notes("ollama", MODEL) is False
    record = chat.record()
    assert record.notes_kept is False and record.notes_off_until.startswith("2031-03-05")
    after = chat.say(ASKS[13])
    assert blocks_in(after) == [len(after["messages"]) - 1] and P.BLOCK_NOTE in after["system"]
    assert all(head not in after["system"] for head in STANDING_HEADS), "the usual form again"
    assert chat.store.get(chat.thread) is None, "nothing stays held"
    # More misses do not bring it back inside the 30 days.
    for ask in ASKS[14:19]:
        chat.say(ask)
    assert pm.keeps_notes("ollama", MODEL) is False and chat.record().notes_miss_run == 0


@pytest.mark.parametrize("lane", LANES)
def test_a_side_question_after_each_answer_makes_every_reply_a_miss_and_it_turns_off(tmp_path, lane):
    """With the Feature lookup on and its routing question off, a reply that
    ends on words is asked ONE side question after its answer. That request
    takes the chat's place on a server that keeps one request, so the next
    reply reuses nothing (measured: 0 of 15). No reply is excused for it:
    twelve of them and the mode is off."""
    chat = OwnChat(tmp_path / "home", lane)
    cfg = chat.platform.config
    cfg.capability_search = cfg.capability_look_first = True
    cfg.capability_route = False
    switch_on(chat.platform)
    pm = chat.platform.providers
    calls, sides = [], 0
    for n, ask in enumerate(ASKS[:13], start=1):
        assert pm.keeps_notes("ollama", MODEL) is True, f"before reply {n}"
        before = len(chat.seen)
        calls.append(chat.say(ask, turn_id=f"turn-side-{n}"))
        sides += len(chat.seen) - before - 1
    assert sides >= 12, "control: a side question followed each answer"
    for a, b in zip(calls, calls[1:]):
        assert b["wire"].startswith(a["wire"]), "control: each reply was sent as the one before plus more"
    assert [c["reused"] for c in calls] == [0] * 13
    assert pm.keeps_notes("ollama", MODEL) is False
    assert chat.record().notes_off_until.startswith("2031-03-05")


@pytest.mark.parametrize("lane", LANES)
def test_with_the_lookup_on_as_the_app_ships_each_request_is_still_the_one_before_plus_more(tmp_path, lane):
    """The app's default: the Feature lookup and its routing question are on
    (the suite switches them off). The routing question is a small request
    sent beside the reply; on the measured server it does not take the
    chat's place, and the stand-in answers it the same way. What this pins
    is the app's half: with the lookup's own tool and brief in every
    request, a reply is still the one before plus more."""
    chat = OwnChat(tmp_path / "home", lane)
    cfg = chat.platform.config
    cfg.capability_search = cfg.capability_look_first = cfg.capability_route = True
    switch_on(chat.platform)
    calls = [chat.say(ask, turn_id=f"turn-lookup-{n}") for n, ask in enumerate(ASKS[:5], start=1)]
    assert len(chat.server.routes) >= 5, "control: the routing question was asked beside each reply"
    assert all("find_capability" in c["names"] for c in calls), "control: the lookup's own tool is held"
    for n, (a, b) in enumerate(zip(calls, calls[1:]), start=2):
        assert b["wire"].startswith(a["wire"]) and b["reused"] > 0.5 * b["tokens"], f"reply {n}"
        assert b["system"] == a["system"]
    assert (chat.record().notes_tried, chat.record().notes_hits) == (4, 4)


# --------------------------------------------------------------------------- #
# (h) a held block is in memory only
# --------------------------------------------------------------------------- #
def _files_holding(root: Path, mark: str) -> "list[str]":
    """Every file under *root* that holds *mark*."""
    found = []
    for path in root.rglob("*"):
        if path.is_file():
            try:
                if mark.encode() in path.read_bytes():
                    found.append(str(path))
            except OSError:
                continue
    return found


@pytest.mark.parametrize("lane", LANES)
def test_nothing_of_a_held_block_is_on_disk_in_the_database_an_event_or_a_log(
        tmp_path, lane, caplog, monkeypatch):
    chat = OwnChat(tmp_path / "home", lane)
    # Everything the app logs, at every level, in both of its logger namespaces
    # (set after the app is built: building it sets their levels).
    caplog.set_level(logging.DEBUG)
    for name in ("iron_jarvis", "ironjarvis"):
        caplog.set_level(logging.DEBUG, logger=name)
    switch_on(chat.platform)
    events: list = []
    bus = chat.platform.event_bus
    publish = bus.publish

    async def heard(type, payload=None, session_id=None):
        events.append((str(type), payload))
        return await publish(type, payload, session_id)

    monkeypatch.setattr(bus, "publish", heard)
    calls = [chat.say(ask) for ask in ASKS[:4]]
    assert len(blocks_in(calls[-1])) == 4 and all(BLOCK_MARK in once_of(c) for c in calls)
    held = chat.store.get(chat.thread)
    assert len(held.blocks) == 4 and all(BLOCK_MARK in b for _d, b in held.blocks.values())
    # The person's own words are never in it: digests and the app's blocks only.
    assert all(ask not in b for ask in ASKS[:4] for _d, b in held.blocks.values())
    assert _held_anywhere(chat.platform.engine, BLOCK_MARK) == [], "a held block is in the database"
    assert _held_anywhere(chat.platform.engine, MODEL), "control: the search reads the database"
    assert Path(chat.platform.config.home).is_relative_to(tmp_path)
    assert _files_holding(tmp_path, BLOCK_MARK) == [], "a held block is on disk"
    assert _files_holding(tmp_path, FILE_MARK), "control: the search reads the files (the ledger holds this one)"
    assert BLOCK_MARK not in caplog.text
    assert "provider.routed" in caplog.text, "control: the log was captured"
    assert events, "control: the replies published events"
    assert BLOCK_MARK not in json.dumps(events, default=str)


# --------------------------------------------------------------------------- #
# (i) a deleted chat's blocks go with it, and all of them when the app stops
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_deleting_the_chat_forgets_its_blocks(tmp_path, lane):
    chat = OwnChat(tmp_path / "home", lane)
    switch_on(chat.platform)
    saved = chat.client.put("/chat/threads/new", json={"title": "Keep", "messages": []})
    assert saved.status_code == 200, saved.text[:300]
    chat.thread = saved.json()["id"]
    chat.say(ASKS[0])
    chat.say(ASKS[1])
    store = chat.store
    assert store.get(chat.thread) is not None and len(store.get(chat.thread).blocks) == 2
    assert chat.client.delete(f"/chat/threads/{chat.thread}").status_code == 200
    assert store.get(chat.thread) is None
    # A reply into the same id afterwards sends no block of the deleted chat.
    third = chat.say(ASKS[2])
    assert blocks_in(third) == [len(third["messages"]) - 1]
    # A chat that was never saved has no row to delete: its blocks go all the same.
    chat.say(ASKS[3])
    assert store.get(chat.thread) is not None
    assert chat.client.delete(f"/chat/threads/{chat.thread}").status_code == 404
    assert store.get(chat.thread) is None


def test_stopping_the_app_forgets_every_chats_blocks(tmp_path):
    from fastapi.testclient import TestClient

    chat = OwnChat(tmp_path / "home", "/chat")
    switch_on(chat.platform)
    chat.say(ASKS[0])
    store = chat.store
    assert len(store) == 1
    with TestClient(chat.app):
        assert len(store) == 1, "control: starting the app clears nothing"
    assert len(store) == 0


# --------------------------------------------------------------------------- #
# (j) the planner and the fullness gauge count the held blocks
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", LANES)
def test_the_planner_counts_the_held_blocks_so_a_full_chat_sheds_history(tmp_path, lane, monkeypatch):
    window = 5_000

    def run(home: Path, on: bool) -> list:
        chat = OwnChat(home, lane)
        chat.platform.config.model_context_windows = {MODEL: window}
        chat.platform.config.context_compaction = {"enabled": False}
        if on:
            switch_on(chat.platform)
        return [chat.say(ask) for ask in ASKS[:16]]

    kept = run(tmp_path / "a", True)
    with monkeypatch.context() as m:
        _never_switching(m)
        once = run(tmp_path / "b", False)
    first_cut = next(n for n, c in enumerate(kept) if "# Earlier in this conversation" in c["system"])
    # The same chat with the blocks sent once still fits whole at that reply:
    # it is the held blocks that filled it sooner.
    assert "# Earlier in this conversation" not in once[first_cut]["system"]
    assert len(kept[first_cut]["messages"]) < len(once[first_cut]["messages"])
    for n, call in enumerate(kept, start=1):
        # The planner made it fit (the per-call fit never had to step in)...
        assert chat_turn.OVERFLOW_NOTE not in call["system"], f"reply {n}"
        size = (estimate_tokens(call["system"]) + estimate_tokens("".join(call["tools"]))
                + sum(estimate_tokens(c) + 4 for _r, c in call["messages"]))
        assert size <= window, f"reply {n}: {size} tokens sent to a {window}-token model"
        # ...and a block was never cut: every one that rides is whole.
        for _r, content in call["messages"]:
            assert content.count(P.ONCE_TOP) == content.count(P.ONCE_BOTTOM) <= 1


@pytest.mark.parametrize("lane", LANES)
def test_the_fullness_gauge_counts_the_held_blocks(tmp_path, lane, monkeypatch):
    """A chat whose blocks are kept in place is larger than its messages
    alone. The gauge (and the summary's trigger, which reads the same
    number) says so: it is larger than the same chat's with the blocks sent
    once by exactly the blocks sent again."""
    def run(home: Path, on: bool) -> "tuple[list, list]":
        chat = OwnChat(home, lane)
        if on:
            switch_on(chat.platform)
        calls, gauges = [], []
        for ask in ASKS[:6]:
            calls.append(chat.say(ask))
            gauges.append(chat.context())
        return calls, gauges

    kept, full = run(tmp_path / "a", True)
    with monkeypatch.context() as m:
        _never_switching(m)
        _once, usual = run(tmp_path / "b", False)
    for n, (call, gauge, control) in enumerate(zip(kept, full, usual), start=1):
        again = [content[len(P.own_words(content)):] for _r, content in call["messages"][:-1]]
        held = sum(estimate_tokens(block) for block in again if block)
        assert (held > 0) is (n > 1), f"reply {n}"
        assert gauge["tokens"] - control["tokens"] == held, f"reply {n}: the gauge does not count what is sent again"
        assert gauge["percent"] >= control["percent"]
    assert full[-1]["tokens"] > usual[-1]["tokens"] + 400


def test_the_summarys_trigger_counts_the_held_blocks_and_not_the_ones_a_summary_covers(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from iron_jarvis.daemon.schemas import ChatBody

    chat = OwnChat(tmp_path / "home", "/chat")
    chat.platform.config.model_context_windows = {MODEL: 4_000}
    d = SimpleNamespace(platform=chat.platform)
    count = 21
    body = ChatBody(messages=[{"role": "user" if i % 2 == 0 else "assistant", "content": f"message {i}"}
                              for i in range(count)])
    block = "\n\n" + P.ONCE_TOP + "\n" + "held words " * 300 + P.ONCE_BOTTOM
    riders = [block if i in (0, 2, 16) else "" for i in range(count)]

    def gauge(**kw) -> dict:
        return asyncio.run(chat_turn._apply_compaction(d, body, "SYSTEM", "ollama", MODEL, **kw))[2]

    plain, held = gauge(), gauge(riders=riders)
    assert held["tokens"] - plain["tokens"] == 3 * estimate_tokens(block)
    # The "suggest" signal and the automatic summary read this same number.
    assert plain["level"] == "ok" and held["level"] != "ok", (plain, held)
    assert gauge(riders=[""] * count) == plain and gauge(riders=None) == plain

    # A stored summary covers the first ten messages: they are not sent, so the
    # blocks beside them (places 0 and 2) are not counted; the one at place 16 is.
    class _Summaries:
        def get(self, key):
            return SimpleNamespace(summary="# Summary so far\nwords", covers=10, stripped=0, trigger="manual")

    monkeypatch.setattr(chat_turn, "_compaction_store", lambda platform: _Summaries())
    covered, covered_held = gauge(), gauge(riders=riders)
    assert covered["compacted"] and covered_held["compacted"] and covered["covers"] == 10
    assert covered_held["tokens"] - covered["tokens"] == estimate_tokens(block)


# --------------------------------------------------------------------------- #
# the two lanes agree, switched on too
# --------------------------------------------------------------------------- #
def test_both_lanes_send_the_same_thing_while_the_blocks_are_kept(tmp_path):
    def run(home: Path, lane: str) -> list:
        chat = OwnChat(home, lane)
        switch_on(chat.platform)
        return [chat.say(ask) for ask in ASKS[:5]]

    post, stream = run(tmp_path / "a", "/chat"), run(tmp_path / "b", "/chat/stream")
    for n, (a, b) in enumerate(zip(post, stream), start=1):
        assert _same_request(a, b, tmp_path / "a", tmp_path / "b"), f"reply {n}: the two lanes differ"
        assert len(blocks_in(a)) == n and a["marks"] == b["marks"]


def test_a_reply_with_no_chat_id_keeps_nothing(tmp_path):
    chat = OwnChat(tmp_path / "home", "/chat", thread="")
    switch_on(chat.platform)
    calls = [chat.say(ask) for ask in ASKS[:3]]
    assert all(blocks_in(c) == [len(c["messages"]) - 1] and P.BLOCK_NOTE in c["system"] for c in calls)
    assert len(chat.store) == 0
    for kw in ({"plain": False}, {"low_trust": True}, {"thread": ""}):
        args = {"active": True, "engine": chat.platform.engine, "thread": "t", **kw}
        assert chat_prefix.StableTurn(**args).plain is False
    assert chat_prefix.StableTurn(active=True, engine=chat.platform.engine, thread="t").plain is True


async def test_a_pane_cut_to_a_few_tools_is_not_the_chat_and_keeps_nothing(tmp_path):
    """The browser sidebar runs the same lane with a ceiling on its tools.
    It is not the chat itself: its request is the usual one and nothing of
    it is held, even on a model whose chats are kept in place."""
    from iron_jarvis.browser.panel import browser_tool_ceiling
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.personas.builtins import BUILTIN_PERSONAS

    chat = OwnChat(tmp_path / "home", "/chat/stream")
    switch_on(chat.platform)
    ceiling = browser_tool_ceiling(chat.platform)
    history: list = []
    for n, ask in enumerate(ASKS[:3], start=1):
        history.append({"role": "user", "content": ask})
        body = ChatBody(messages=list(history), auto_tools=True, thread_id="t-pane", provider="ollama", model=MODEL)
        before = len(chat.seen)
        gen = await chat_routes.stream_chat_turn(
            chat.platform, BUILTIN_PERSONAS, body, tool_ceiling=ceiling, arm_family=ceiling)
        async for _ in gen:
            pass
        call = chat.seen[before]
        assert blocks_in(call) == [len(call["messages"]) - 1], f"reply {n}"
        assert P.BLOCK_NOTE in call["system"] and P.KEPT_NOTE not in call["system"], f"reply {n}"
        history.append({"role": "assistant", "content": f"Answer number {before + 1}."})
    assert chat.store.get("t-pane") is None
