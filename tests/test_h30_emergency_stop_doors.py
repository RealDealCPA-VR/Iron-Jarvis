"""H-30: Emergency stop and every door that starts work on another of your
computers (the same kind as 12-c's finding).

The list, and where each side is proven (docs/rules/messaging.md, the 12-c
entry, names each):

* 12-c coding work from the phone: ``tests/test_h30_peer_code_phone.py``.
* 41-c a chat sent, 41-d a coding session sent: the sending side is a
  person's press only (an unattended run is refused, ``attended_only``, and
  the phone's own chat lane never arms ``send_to_computer`` from words); the
  receiving side refuses at its door before any file travels (41-c:
  ``test_emergency_stop_on_the_desk_refuses_at_its_door_before_any_file_travels``;
  41-d: below).
* 42-a a paired computer's models: the call is made by a run of THIS
  computer, and Emergency stop here refuses a run that starts on its own at
  the run door before it calls anything (below); the other computer starts
  nothing for a call (no run, no tool, nothing kept), so there is nothing
  for its Emergency stop to hold.
* 42-b queued tasks sent to another computer:
  ``tests/test_next_leaps_42b_pool_queue.py``
  (``test_emergency_stop_holds_it_here_and_asks_nobody``, and the desk's own
  Emergency stop leaves no free slot there).
* Review 4 of H-30: ``delegate_remote``, ``delegate``'s remote branch and
  ``consult`` (a task or a question handed to a remote agent the user
  registered, a paired computer among them): the phone's own chat never
  arms them (below, through the real phone door and the real POST lane); a
  run that started on its own is refused at the run door
  (``tests/test_h30_emergency_stop_models.py``); the receiving Iron Jarvis
  refuses at its task door (``tests/test_another_jarvis_v13570.py``).
"""

from __future__ import annotations

import shutil

import pytest

from iron_jarvis.agents import hand_over as HO
from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL, EmergencyStopOn
from iron_jarvis.core.models import AgentType
from iron_jarvis.daemon.routes import peers as R
from tests.test_next_leaps_41c_hand_over import _fresh, lan  # noqa: F401 — fixtures

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
async def test_emergency_stop_on_the_desk_refuses_a_coding_session_at_its_door_before_any_file_travels(
        tmp_path, lan, monkeypatch):
    from tests.test_next_leaps_41c_hand_over import _nothing_arrived, _records
    from tests.test_next_leaps_41d_hand_over_code import (
        A_HOST,
        B_HOST,
        _card_body,
        _client,
        _hand_overs_sent,
        _pair,
        _repo,
        _session,
        _two,
    )

    # The pairing's guess at this PC's own address opens a socket: none here.
    monkeypatch.setattr(R, "_lan_guess", lambda: "")
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    tid = _session(a, _repo(tmp_path))
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        b.state.platform.config.autonomy_kill_switch = True
        r = await ca.post("/peers/desk/hand-over", json=await _card_body(ca, tid))
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == HO._their_words(409, EMERGENCY_STOP_REFUSAL, "desk")  # noqa: SLF001
        assert len(_hand_overs_sent(net)) == 1, "the coding session was offered once"
        _nothing_arrived(net, b)
    (rec,) = _records(a)
    assert rec.state == HO.FAILED and rec.outcome == HO.NOT_SENT


class _Model:
    """The POST lane's model: round 0 asks for one tool, round 1 answers."""

    default_provider = "mock"

    def __init__(self, call):
        self.n = 0
        self.call = call
        self.offered: list[list[str]] = []

    async def complete(self, **kw):
        from iron_jarvis.providers.adapters.base import LLMResponse
        from iron_jarvis.providers.router import RouteResult

        self.offered.append([str(t.get("name")) for t in kw.get("tools") or []])
        self.n += 1
        calls = [self.call] if self.n == 1 else []
        return RouteResult(LLMResponse(text="" if calls else "ok", tool_calls=calls, usage={}), "mock", "mock")


@pytest.mark.parametrize("comm_trust", ["low", "full"])
@pytest.mark.parametrize("name,args,words", [
    ("delegate_remote", {"agent": "desk", "task": "add hello.py"}, "send this task to my other computer"),
    ("delegate", {"agent_type": "remote:desk", "task": "add hello.py"}, "have a helper on my desk handle this"),
    ("consult", {"agent": "remote:desk", "question": "add hello.py"}, "ask my desk what it thinks of this"),
    ("send_to_computer", {"computer": "desk"}, "send this chat to my desk"),
])
async def test_the_phones_own_chat_hands_nothing_to_another_computer_under_emergency_stop(
        tmp_path, monkeypatch, lan, comm_trust, name, args, words):
    """Review 4 of H-30 (the reviewer's note: ``delegate_remote`` was not in
    the survey). Through the real phone door and the real POST lane, with
    THIS computer's Emergency stop on and the phone chat at either trust: a
    model that asks to hand the work to the paired desk (each door that can)
    is refused before anything leaves, because the phone's own chat never
    arms any of them (ask-tier tools: the POST lane arms none from words or
    from a lookup, and the phone door names none; ``consult`` is never a
    chat tool). Not one request reaches the desk."""
    from iron_jarvis.daemon.chat_turn import run_chat_turn
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests._fakes.phone_back import telegram_back
    from tests._fakes.phone_files import ME, poller
    from tests.test_leap12c_peer_code import B_HOST, _rig, _say

    a, b, net, repo, fake, _poll = await _rig(tmp_path, monkeypatch, lan)
    p = a.state.platform
    p.config.comm_trust = comm_trust
    p.config.autonomy_kill_switch = True
    model = _Model(ToolCall(id="c1", name=name, arguments=args))
    monkeypatch.setattr(p, "router", model)
    poll = poller(p, telegram_back(fake, chat_id=ME), turn=run_chat_turn)
    poll.thread_store.resolve("tg", str(ME), "Val")
    before = len(net.calls)
    res = await _say(poll, fake, 1, words)
    assert res["status"] == "chat", (res, fake.texts)
    assert model.n == 2 and name not in model.offered[0], model.offered
    sent = [c for c in net.calls[before:] if c["method"] != "GET" and B_HOST in c["url"]]
    assert sent == [], [c["url"] for c in sent]
    # Nothing ran here either: no ledger row of it says it ran.
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation

    with session_scope(p.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.tool == name)))
    assert all(not r.ok for r in rows), [(r.ok, r.output) for r in rows]
