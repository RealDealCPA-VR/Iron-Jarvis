"""Your phone (next leaps 11-a, sixth review): a card for a tool held for the
PC waits for the PC, and a destination (Slack, Telegram, email) never allows
it (D-11.2: always-ask cards wait for the PC; the north star's "trustworthy
before helpful").

  H1 no destination is given an answer for a held card, and none is sent
     its alert (``comm/prompts._held_card``, like a safety card); an
     ordinary card and ``channel_toggle``'s "off" still are.
  H2 the registry itself (``ChatApprovals.resolve``) refuses an Allow
     answered by a destination (``actor="phone"``) or inside a turn a
     destination's message started; a no is kept; the PC's Allow is kept.
  H3 a typed "approve" (or ``/answer approve``) and a button press on a held
     card's prompt are told it waits for the PC, allow nothing and leave the
     prompt open; a typed "deny" is kept.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.comm import InboundMessage
from iron_jarvis.comm.models import PendingPromptRecord
from iron_jarvis.comm.prompts import (
    APPROVAL_KIND,
    approval_button_data,
    approval_question,
    handle_workflow_waiting,
)
from iron_jarvis.core.approvals import ChatApprovals
from iron_jarvis.core.db import session_scope
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone.context import FROM_DESTINATION, STARTED_FROM
from tests._fakes.phone_back import FakeTelegramBack, press, telegram_back
from tests._fakes.phone_files import ME, poller

pytestmark = pytest.mark.usefixtures("no_network")

HELD_CARDS = [
    ("webhook_add", {"slug": "x", "direction": "inbound"}),
    ("app_connect", {"name": "x"}),
    ("channel_toggle", {"name": "x", "mode": "two_way"}),
    ("channel_toggle", {"name": "x", "mode": "chat"}),
]
OPEN_CARDS = [
    ("shell", {"command": "dir"}),
    ("channel_toggle", {"name": "x", "mode": "off"}),
]


def _event(approval_id: str, tool: str, args: dict) -> dict:
    return {"type": "approval.requested",
            "payload": {"approval_id": approval_id, "tool": tool, "args": dict(args), "timeout_s": 300}}


def _rig(platform):
    fake = FakeTelegramBack([])
    poll = poller(platform, telegram_back(fake, chat_id=ME))
    poll.thread_store.resolve("tg", str(ME), "Val")
    poll.notifier.engine = platform.engine
    approvals = ChatApprovals()
    platform.approvals = approvals
    return fake, poll, approvals


def _status(platform, prompt_id: str) -> str:
    with session_scope(platform.engine) as db:
        return db.get(PendingPromptRecord, prompt_id).status


# --------------------------------------------------------------------------- #
# H1 kept off destinations
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool,args", HELD_CARDS)
async def test_a_held_card_reaches_no_destination(platform, tool, args):
    fake, poll, approvals = _rig(platform)
    approval_id, _fut = approvals.request(tool, dict(args), session_id="s1")
    event = _event(approval_id, tool, args)
    regs = handle_workflow_waiting(event, store=poll.prompt_store, notifier=poll.notifier,
                                   thread_store=poll.thread_store)
    out = poll.notifier.on_event(event)
    assert regs == [] and out == {}
    assert fake.sent == []


@pytest.mark.parametrize("tool,args", OPEN_CARDS)
async def test_an_ordinary_card_still_reaches_its_destination(platform, tool, args):
    fake, poll, approvals = _rig(platform)
    approval_id, _fut = approvals.request(tool, dict(args), session_id="s1")
    event = _event(approval_id, tool, args)
    regs = handle_workflow_waiting(event, store=poll.prompt_store, notifier=poll.notifier,
                                   thread_store=poll.thread_store)
    poll.notifier.on_event(event)
    assert len(regs) == 1
    assert fake.sent, "the alert was not sent"


# --------------------------------------------------------------------------- #
# H2 the registry
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool,args", HELD_CARDS)
async def test_the_registry_refuses_a_destinations_allow_for_a_held_card(tool, args):
    reg = ChatApprovals()
    one, _f1 = reg.request(tool, dict(args))
    two, _f2 = reg.request(tool, dict(args))
    three, _f3 = reg.request(tool, dict(args))
    assert reg.resolve(one, "once", actor="phone") is False
    assert reg.resolve(one, "conversation", actor="phone") is False

    async def in_a_destinations_turn():
        STARTED_FROM.set(FROM_DESTINATION)
        return reg.resolve(two, "once", actor="app")

    assert await asyncio.create_task(in_a_destinations_turn()) is False
    assert reg.resolve(one, "deny", actor="phone") is True  # a no is kept
    assert reg.resolve(three, "once", actor="app") is True  # the PC's Allow


@pytest.mark.parametrize("tool,args", OPEN_CARDS)
async def test_a_destination_may_still_allow_an_ordinary_card(tool, args):
    reg = ChatApprovals()
    one, _f = reg.request(tool, dict(args))
    assert reg.resolve(one, "once", actor="phone") is True


# --------------------------------------------------------------------------- #
# H3 a typed answer and a button press
# --------------------------------------------------------------------------- #


def _prompt_for(poll, approval_id: str, tool: str):
    """A prompt row for the card, as one made before this release would be."""
    return poll.prompt_store.register(APPROVAL_KIND, approval_id, approval_question(tool),
                                      ["approve", "deny"], "tg", str(ME), "")


def _msg(text: str, update_id: int = 1) -> InboundMessage:
    return InboundMessage(sender_id=str(ME), text=text, update_id=update_id, reply_to=str(ME))


@pytest.mark.parametrize("said", ["approve", "/answer approve", "1"])
async def test_a_typed_allow_on_a_held_card_waits_for_the_pc(platform, said):
    fake, poll, approvals = _rig(platform)
    tool, args = HELD_CARDS[0]
    approval_id, fut = approvals.request(tool, dict(args), session_id="s1")
    rec = _prompt_for(poll, approval_id, tool)
    ch = poll.notifier._channels["tg"]  # noqa: SLF001
    res = await poll._handle("tg", ch, _msg(said))  # noqa: SLF001
    assert res["status"] == "approval_held", res
    assert not fut.done()
    assert _status(platform, rec.id) == "open"
    assert any(A.CARD_WAITS_FOR_PC + A.held_words(tool, args) in t for t in fake.texts), fake.texts
    # A no from the destination is kept.
    res = await poll._handle("tg", ch, _msg("deny", 2))  # noqa: SLF001
    assert res["status"] == "approval_answered"
    assert await asyncio.wait_for(fut, 5) == "deny"


async def test_a_pressed_allow_on_a_held_card_waits_for_the_pc(platform):
    fake, poll, approvals = _rig(platform)
    tool, args = HELD_CARDS[2]
    approval_id, fut = approvals.request(tool, dict(args), session_id="s1")
    rec = _prompt_for(poll, approval_id, tool)
    fake.updates = [press(5, approval_button_data(approval_id, 1), sender=ME)]
    res = await poll.poll_once()
    await poll.drain()
    assert res[0]["status"] == "approval_held" and res[0]["pressed"] is True, res
    assert not fut.done()
    assert _status(platform, rec.id) == "open"
    assert any(A.CARD_WAITS_FOR_PC in t for t in fake.texts), fake.texts
