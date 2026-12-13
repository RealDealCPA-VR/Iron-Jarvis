"""H-30: Emergency stop and a paired computer's models (42-a): the call is
made by a run of THIS computer, and Emergency stop here refuses a run that
starts on its own at the run door, before it calls anything. The other
computer starts nothing for a call (no run, no tool, nothing kept), so there
is nothing there for its own Emergency stop to hold. The rest of the list:
``tests/test_h30_emergency_stop_doors.py``."""

from __future__ import annotations

import pytest

from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL, EmergencyStopOn
from iron_jarvis.core.models import AgentType
from iron_jarvis.daemon.routes import peers as R
from tests.test_next_leaps_42a_peer_models import lan  # noqa: F401 — a fixture (three hosts)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]


async def test_emergency_stop_here_refuses_a_run_on_the_desks_model_before_it_calls_anything(tmp_path, lan, monkeypatch):
    from tests.test_next_leaps_42a_peer_models import LOCAL_MODEL, _close, _peer_provider, _setup

    monkeypatch.setattr(R, "_lan_guess", lambda: "")  # no socket for the pairing's address guess
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        a.state.platform.config.autonomy_kill_switch = True
        before = len(net.calls)
        with pytest.raises(EmergencyStopOn) as err:
            await a.state.d.orchestrator.create_session(
                "Say hi", AgentType.SUPERVISOR, provider=prov, model=LOCAL_MODEL, origin="schedule:every-morning")
        assert str(err.value) == EMERGENCY_STOP_REFUSAL
        assert [c["url"] for c in net.calls[before:] if "/peer/v1/models" in c["url"]] == [], \
            "a run that started on its own asked the desk's model while Emergency stop was on"
    finally:
        await _close(ca, cb)
