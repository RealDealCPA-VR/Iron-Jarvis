"""H-30 (the fix release for 12-c's validator): coding work sent to another
of your computers from the phone.

* Emergency stop on THIS computer holds it back: read right before the card
  and again right before Start is sent, refused in 12-a's words, and an
  Emergency stop that cannot be read refuses too (it never reads as off).
  Emergency stop on the OTHER computer refuses there, by that computer's
  name, at the card, at Start, and when the night shift would start it.

Two Iron Jarvis daemons in one process (the laptop and the desk, each its
own home, joined by a stand-in network on made-up addresses, never a real
port), as ``tests/test_leap12c_peer_code.py``.
"""

from __future__ import annotations

import pytest

from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import peer_code as PCD
from iron_jarvis.peers import link as L
from iron_jarvis.peers.code_door import not_listed_words  # noqa: F401 — the door is installed
from tests._fakes.phone_files import ME
from tests.test_leap12c_peer_code import (  # noqa: F401 — ``lan`` is a fixture
    _desk_tasks,
    _rig,
    _rows,
    _say,
    _started,
    lan,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]


def _asked_desk(net, *, check: "bool | None" = None) -> list:
    """The requests the laptop sent the desk's code door (``check``: only
    the card's check, only the Start, or both)."""
    out = []
    for c in net.calls:
        if "/peer/v1/code" not in c["url"]:
            continue
        if check is None:
            out.append(c)
            continue
        if c["method"] != "POST" or not c["url"].endswith("/peer/v1/code"):
            continue
        is_check = b'"check": true' in c["body"] or b'"check":true' in c["body"]
        if is_check is check:
            out.append(c)
    return out


def _open_cards(a) -> list:
    from sqlmodel import select

    from iron_jarvis.comm.models import PendingPromptRecord
    from iron_jarvis.core.db import session_scope

    with session_scope(a.state.platform.engine) as db:
        return [r.id for r in db.exec(select(PendingPromptRecord)).all()
                if r.kind == "code_start" and r.status == "open"]


# --------------------------------------------------------------------------- #
# Emergency stop on THIS computer (the laptop the phone talks to)
# --------------------------------------------------------------------------- #


async def test_emergency_stop_here_refuses_the_card_and_asks_the_other_computer_nothing(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    a.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net) == [], "the desk was asked while Emergency stop was on here"
    assert _open_cards(a) == [] and _desk_tasks(b) == [] and _rows(a) == []


async def test_emergency_stop_turned_on_here_after_the_card_refuses_start_and_sends_nothing(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    a.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net, check=False) == [], "Start was sent while Emergency stop was on here"
    assert _desk_tasks(b) == [] and _rows(a) == [], "something was kept"


async def test_emergency_stop_turned_on_while_the_desk_answers_the_card_shows_no_card(
        tmp_path, monkeypatch, lan):
    """Read again RIGHT BEFORE the card: the desk's answer takes time, and
    the switch turned on meanwhile keeps the card from being shown."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    real_code = L.code

    async def code_then_stop(address, token, body):
        out = await real_code(address, token, body)
        a.state.platform.config.autonomy_kill_switch = True
        return out

    monkeypatch.setattr(L, "code", code_then_stop)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _open_cards(a) == [], "a card was kept while Emergency stop was on"


async def test_emergency_stop_turned_on_while_start_gets_ready_sends_nothing(tmp_path, monkeypatch, lan):
    """Read again RIGHT BEFORE Start is sent: the room the ending comes home
    through is opened first, and the switch turned on meanwhile holds it."""
    from iron_jarvis.agents import remote as RA

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    real_open = RA.open_handoff_room

    async def open_then_stop(*args, **kwargs):
        out = await real_open(*args, **kwargs)
        a.state.platform.config.autonomy_kill_switch = True
        return out

    monkeypatch.setattr(RA, "open_handoff_room", open_then_stop)
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net, check=False) == [] and _desk_tasks(b) == []


class _Unreadable:
    """A configuration whose Emergency stop cannot be read."""

    def __init__(self, real) -> None:
        self._real = real

    @property
    def autonomy_kill_switch(self):
        raise OSError("the settings file could not be read")

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.parametrize("unreadable", ["raises", "no_config"])
async def test_an_emergency_stop_that_cannot_be_read_refuses_and_never_reads_as_off(
        tmp_path, monkeypatch, lan, unreadable):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.harness import phone_code as PC

    platform = a.state.platform
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine))
    if unreadable == "raises":
        monkeypatch.setattr(platform, "config", _Unreadable(platform.config))
    else:
        monkeypatch.setattr(platform, "config", None)
    card = await PCD.propose(platform, who, "desk", "shop", "fix it")
    assert card.ok is False and card.words == PCD.EMERGENCY_UNREADABLE, card
    assert _asked_desk(net) == []


async def test_an_emergency_stop_that_cannot_be_read_at_start_sends_nothing(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    monkeypatch.setattr(a.state.platform, "config", _Unreadable(a.state.platform.config))
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {PCD.EMERGENCY_UNREADABLE}", fake.texts[-1]
    assert _asked_desk(net, check=False) == [] and _desk_tasks(b) == []


# --------------------------------------------------------------------------- #
# Emergency stop on the OTHER computer (the desk): refused there, by its name
# --------------------------------------------------------------------------- #


async def test_emergency_stop_on_the_desk_refuses_start_there_by_its_name(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    b.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: desk said: {EMERGENCY_STOP_REFUSAL}", \
        fake.texts[-1]
    assert _desk_tasks(b) == [], "the desk kept a task while its Emergency stop was on"
    [row] = _rows(a)
    assert row.state == PCD.REFUSED


async def test_emergency_stop_on_the_desk_after_start_keeps_its_night_shift_from_starting_it(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    b.state.platform.config.autonomy_kill_switch = True
    await night_routes.night_pass(b.state.d)
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.QUEUED, "it started under Emergency stop"
