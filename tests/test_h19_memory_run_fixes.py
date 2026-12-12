"""H-19, item 3 (15-c), parts (b) and (c).

(b) That's wrong on the owner's own preference in an agent run's box: the
page now sends it through the one door with the run's session (``POST
/memory/used/fix`` with ``session_id``; dashboard/__tests__/memory-used-fix
.test.tsx pins the page half), and the DAEMON checks the preference was
given to THAT run before it changes anything. Before H-19 the page called
the preference's own route, which changes any preference, so the check was
the page's alone.

(c) ``agents/runtime.py``'s no-recording guard for another computer's task
(``run_used`` is never written for a ``remote:`` origin) gets a test of its
own: the validator found its break green (the serving guard hid it).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentType, Session
from iron_jarvis.learning import preferences as P
from iron_jarvis.memory import used as U

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


@pytest.fixture()
def app(tmp_path):
    from iron_jarvis.daemon.app import create_app

    U.forget_turns()
    yield create_app(str(tmp_path / "home"))
    U.forget_turns()


def _run_with(engine, items) -> str:
    with session_scope(engine) as db:
        row = Session(task="tidy up", agent_type=AgentType.BUILDER, workspace_path=".",
                      options_json=json.dumps({}), used_json=U.run_record(items))
        db.add(row)
        db.commit()
        return row.id


def test_a_preference_not_given_to_the_run_is_refused_and_one_given_to_it_is_fixed(app):
    """MUTATION (red): drop the ``item is None`` refusal in
    ``routes/memory_fix.memory_used_fix`` -> the preference the run was
    never given is forgotten."""
    engine = app.state.platform.engine
    given = P.add_lesson(engine, "Always give prices with the currency symbol first")
    other = P.add_lesson(engine, "Write dates as day month year")
    item = U.finish([U.make("preference", given.id, given.text, fix=U.CHANGE_FIXES)])[0]
    sid = _run_with(engine, [item])
    client = TestClient(app)

    refused = client.post("/memory/used/fix", json={
        "turn_id": "", "kind": "preference", "item_id": other.id, "action": "forget", "session_id": sid})
    assert refused.status_code == 404, refused.text
    ids = {p["id"] for p in P.list_preferences(engine).get("kept", [])}
    assert other.id in ids, "nothing changed"

    done = client.post("/memory/used/fix", json={
        "turn_id": "", "kind": "preference", "item_id": given.id, "action": "forget", "session_id": sid})
    assert done.status_code == 200, done.text
    ids = {p["id"] for p in P.list_preferences(engine).get("kept", [])}
    assert given.id not in ids and other.id in ids


def test_another_computers_task_records_nothing_on_its_row(app, monkeypatch):
    """(c) A task from another computer (origin ``remote:``) never keeps a
    "From memory" list on its row, even when a grounding hop it still runs
    (the project's context: ``run_skips_memory`` skips every other hop) told
    it something. The control: the same run started on this PC keeps it.
    MUTATION (red): drop ``if not remote_run:`` before ``self._keep_used``
    in ``agents/runtime.py`` -> the remote run's row keeps the item."""
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.runtime import AgentRuntime
    from iron_jarvis.agents.types import get_agent_definition

    platform = app.state.platform

    def project_context(self, session):
        U.note("project", "kn-1", "Price list rules")
        return "\n\n# Project\nPrice list rules: round to the nearest 5."

    monkeypatch.setattr(AgentRuntime, "_project_context", project_context)

    async def go(origin):
        session = await Orchestrator(platform).create_session(
            "say hello", AgentType.BUILDER, project_id="proj-h19", origin=origin)
        await AgentRuntime(platform).run(session, get_agent_definition(AgentType.BUILDER))
        with session_scope(platform.engine) as db:
            return str(db.get(Session, session.id).used_json or "")

    here = asyncio.run(go(None))
    assert "kn-1" in here, "the control: a run on this PC keeps what the hop told it"
    assert asyncio.run(go("remote:desk-h19")) == ""
