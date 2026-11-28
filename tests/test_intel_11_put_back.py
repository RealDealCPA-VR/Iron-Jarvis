"""The intelligence plan, release 11 (the reach of WORKFLOW VERSIONS): an
earlier version of a saved workflow can be seen and PUT BACK from the
Workflows page and from chat, not only through a route nobody calls.

Pinned, each with the way it would fail:

* the Workflows list says how many earlier versions each workflow has, and
  the versions route says each one in plain words (its date, its steps);
* putting one back goes through the one save check, keeps what it replaced
  as an earlier version (so it can be put back the same way), and "uses no
  model" is worked out again from the steps put back;
* chat: ``workflow_versions`` (reads, allow) lists them in words;
  ``workflow_put_back`` (asks on the card, with an Undo) puts the newest
  one back, or the one named, through the same save check, refused in its
  words; "put my … workflow back the way it was" arms both, "what did this
  workflow look like before?" arms the reader only (a question);
* a run that is not the user's own (low trust) may not put one back.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings import records
from iron_jarvis.workflows.store import WorkflowStore
from tests.test_chat_approvals_v1187 import _drive_stream
from tests.test_settings_chat_tools_v1321 import _body, _calls_stream, _done, _undo_card

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

NO_MODEL = "It runs the same way each time and uses no model."


def _read(path: str) -> dict:
    return {"name": "Read", "kind": "tool", "tool": "read_file", "args": {"path": path}}


THINK = {"name": "Think", "kind": "agent", "agent": "builder", "task": "sum it up"}


@pytest.fixture
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    return app


def _row(client, name: str) -> dict:
    return [w for w in client.get("/workflows").json()["workflows"] if w["name"] == name][0]


# --------------------------------------------------------------------------- #
# the routes the page reads
# --------------------------------------------------------------------------- #
def test_the_list_counts_earlier_versions_and_each_is_said_in_words(desk):
    c = TestClient(desk)
    assert c.post("/workflows", json={"name": "monday", "steps": [_read("a.csv")]}).status_code == 200
    assert _row(c, "monday")["versions"] == 0
    assert c.post("/workflows", json={"name": "monday", "steps": [_read("a.csv"), THINK]}).status_code == 200
    assert _row(c, "monday")["versions"] == 1
    (v,) = c.get("/workflows/monday/versions").json()["versions"]
    assert v["steps"] == 1 and v["names"] == ["Read"]
    assert v["words"] == "1 step: Read"


def test_putting_back_works_out_no_model_again_and_keeps_what_it_replaced(desk):
    c = TestClient(desk)
    c.post("/workflows", json={"name": "monday", "steps": [_read("a.csv")]})
    assert _row(c, "monday")["same_way"] == NO_MODEL
    c.post("/workflows", json={"name": "monday", "steps": [_read("a.csv"), THINK]})
    assert _row(c, "monday")["same_way"] == ""  # an agent step: a model is asked
    (v,) = c.get("/workflows/monday/versions").json()["versions"]
    res = c.post(f"/workflows/monday/versions/{v['id']}/restore")
    assert res.status_code == 200
    assert _row(c, "monday")["same_way"] == NO_MODEL  # worked out again
    kept = c.get("/workflows/monday/versions").json()["versions"]
    assert kept[0]["names"] == ["Read", "Think"]  # what it replaced, newest, ready to put back too


# --------------------------------------------------------------------------- #
# chat
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("words", [
    "put my Monday summary workflow back the way it was",
    "put the monday workflow back to its earlier version",
])
def test_putting_it_back_in_words_arms_the_reader_and_the_change(words):
    got = records.record_tools_for(words)
    assert "workflow_versions" in got and "workflow_put_back" in got


def test_a_question_about_before_arms_the_reader_only():
    got = records.record_tools_for("what did this workflow look like before?")
    assert "workflow_versions" in got and "workflow_put_back" not in got


def test_the_tiers_are_a_reader_and_a_change_that_asks():
    assert records.RECORD_TOOL_TIERS["workflow_versions"] == "allow"
    assert records.RECORD_TOOL_TIERS["workflow_put_back"] == "ask"
    from iron_jarvis.core.trust import LOW_TRUST_DENY

    assert "workflow_put_back" in LOW_TRUST_DENY


def _app(tmp_path, specs):
    app = create_app(str(tmp_path / "home"))
    app.state.platform.router.stream = _calls_stream(specs)
    return app


async def _approve(app, seen):
    from tests.test_chat_approvals_v1187 import _asgi_post

    async def approve(data):
        seen.append(data["tool"])
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    return approve


@pytest.mark.asyncio
async def test_chat_lists_the_earlier_versions_in_words(tmp_path):
    app = _app(tmp_path, [("workflow_versions", {"name": "monday"})])
    store = WorkflowStore(app.state.platform.engine)
    store.save("monday", [_read("a.csv")], "")
    store.save("monday", [_read("a.csv"), THINK], "")
    seen: list[str] = []
    frames = await _drive_stream(app, _body("what did the monday workflow look like before?"),
                                 await _approve(app, seen))
    assert seen == []  # it only reads: no card
    out = json.dumps(frames, ensure_ascii=False)
    assert "has 1 earlier version, newest first" in out and "1 step: Read" in out


@pytest.mark.asyncio
async def test_chat_puts_the_newest_earlier_version_back_on_a_card_with_an_undo(tmp_path):
    app = _app(tmp_path, [("workflow_put_back", {"name": "monday"})])
    store = WorkflowStore(app.state.platform.engine)
    store.save("monday", [_read("a.csv")], "")
    store.save("monday", [_read("a.csv"), THINK], "")
    store.save("monday", [_read("a.csv"), THINK, _read("b.csv") | {"name": "Again"}], "")
    seen: list[str] = []
    frames = await _drive_stream(app, _body("put my monday workflow back the way it was"), await _approve(app, seen))
    assert seen == ["workflow_put_back"]  # it asks first
    # the NEWEST earlier version, never the oldest
    assert [s["name"] for s in json.loads(store.get("monday").steps_json)] == ["Read", "Think"]
    cards = [c for c in _done(frames)["config_cards"] if c.get("title") == "Workflow put back"]
    assert len(cards) == 1 and cards[0]["old"] == "3 steps" and cards[0]["new"] == "2 steps"
    await _undo_card(app, cards[0])
    assert [s["name"] for s in json.loads(store.get("monday").steps_json)] == ["Read", "Think", "Again"]


@pytest.mark.asyncio
async def test_chat_s_put_back_is_refused_in_the_save_check_s_words(tmp_path):
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.workflows.models import WorkflowVersionRecord

    app = _app(tmp_path, [("workflow_put_back", {"name": "monday"})])
    store = WorkflowStore(app.state.platform.engine)
    rec = store.save("monday", [_read("a.csv")], "")
    with session_scope(app.state.platform.engine) as db:
        db.add(WorkflowVersionRecord(workflow_id=rec.id, steps_json=json.dumps(
            [{"name": "Odd", "kind": "tools", "tool": "read_file"}])))
        db.commit()
    seen: list[str] = []
    frames = await _drive_stream(app, _body("put my monday workflow back the way it was"), await _approve(app, seen))
    assert "steps[0]" in json.dumps(frames, ensure_ascii=False)
    assert [s["name"] for s in json.loads(store.get("monday").steps_json)] == ["Read"]  # unchanged


def test_nothing_to_put_back_is_said(desk):
    import asyncio

    from iron_jarvis.tools.base import ToolContext

    p = desk.state.platform
    WorkflowStore(p.engine).save("monday", [_read("a.csv")], "")
    tool = p.registry.get("workflow_put_back")
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    got = asyncio.run(tool.execute({"name": "monday"}, ctx))
    assert got.ok is False and got.error == "The workflow “monday” has no earlier version to put back."


SAME = "That version is the same as the workflow now, so nothing changed."


def _same_again(store):
    """A version identical to the workflow now: changed, then changed back."""
    store.save("monday", [_read("a.csv")], "")
    store.save("monday", [_read("a.csv"), THINK], "")
    store.save("monday", [_read("a.csv")], "")  # back by hand: the newest earlier version is [Read, Think]
    return [v for v in store.versions("monday") if json.loads(v.steps_json) == [_read("a.csv")]][0]


def test_putting_back_a_version_the_same_as_now_says_nothing_changed(desk):
    c = TestClient(desk)
    store = WorkflowStore(desk.state.platform.engine)
    same = _same_again(store)
    before = len(store.versions("monday"))
    res = c.post(f"/workflows/monday/versions/{same.id}/restore")
    assert res.status_code == 200 and res.json()["unchanged"] is True and res.json()["note"] == SAME
    assert len(store.versions("monday")) == before  # no new version


def test_chat_says_nothing_changed_with_no_card(desk):
    import asyncio

    from iron_jarvis.tools.base import ToolContext

    p = desk.state.platform
    store = WorkflowStore(p.engine)
    same = _same_again(store)
    before = len(store.versions("monday"))
    tool = p.registry.get("workflow_put_back")
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    got = asyncio.run(tool.execute({"name": "monday", "version": same.id}, ctx))
    assert got.ok is True and got.output == SAME
    assert not (got.data or {}).get("record_change")  # no card
    assert len(store.versions("monday")) == before
