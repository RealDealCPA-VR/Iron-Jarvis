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
