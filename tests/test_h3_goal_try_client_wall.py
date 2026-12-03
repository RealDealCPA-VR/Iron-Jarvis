"""H-3 (the client wall): a goal's try names a client only in its goal's
own words.

Since 08-b a goal's try is told more than the goal: its list's items (a
model adds them with ``worklist_add``) and, on every try after the first,
the previous try's report. A run's CLIENT WALL
(``agents/runtime._own_client_wall`` -> ``workmap.clients.wall.turn_wall``)
reads the run's task as the OWNER's words to decide which confirmed clients
the run may be told about. Read whole, a client a MODEL named in a list item
or a report opened that client's work record to the try. What a model wrote
is data, never the owner's words: the wall now reads a goal's try through
``goals.goal_list.shown_task_of`` (the goal's contract and "Done when" only).

Pinned through the layer that refuses, never a stub of it: the real daemon
(``create_app``, a scratch root), two clients confirmed on the real client
record, a work record built by the real ``work_map``, the real goal engine,
orchestrator and agent loop, the real ``work_history`` tool and its real
wall, and a stand-in model (no real model is called) that adds the list item
on the first try and looks up both clients' work on the second:

* the second client, named only in what the model wrote (a list item; the
  previous try's report), is REFUSED and the refusal is recorded on the
  try's own tool call; the first client, named in the owner's goal, is read
  exactly as before;
* the try is still TOLD the second client's name (what a try is told never
  changes);
* a goal started in a project whose folder is a confirmed client's runs in
  that folder and is told that client's work by the folder rule, though its
  goal's words never name it; a client named only in a list item is still
  refused there;
* a run that is not a goal's try reads its whole task as before, even when
  that task holds the list block's heading;
* a run from another app or another computer still reads no owner words
  (``tests/test_next_leaps_44a_app_tasks.py``,
  ``tests/test_second_review_remote_run_v1509.py``).

Made-up names and folders only.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentType, ChatThreadRecord, ToolInvocation
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.goal_list import LIST_INSTRUCTION, LIST_TITLE, PROGRESS_TITLE, shown_task_of
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter
from iron_jarvis.workmap import keys
from iron_jarvis.workmap.clients import names, store, wall
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import CLIENT_CONFIRMED, WorkClient, WorkClientFolder
from iron_jarvis.workmap.tools import NAME_THE_CLIENT

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

FIRST_ID, FIRST = "client_0000000000a1", "Ashcombe"
SECOND_ID, SECOND = "client_0000000000b2", "Brindley"
FIRST_WORK, SECOND_WORK = "Ashcombe brochure layout", "Brindley logo refresh"
CONTRACT = f"Gather the brochure files for {FIRST}."
DONE = "Looked up the earlier work."


class _Worker(MockLLMAdapter):
    """The model: on a goal's first try it adds ``item`` to the goal's
    list and reports ``report``; on any other run it looks up both clients'
    earlier work, then finishes. Records the wall it was called inside."""

    provider = "mock"
    model = "mock-1"

    def __init__(self, item: str = "", report: str = "Added one item to the list.") -> None:
        super().__init__([])
        self.item, self.report = item, report
        self.steps: dict[str, int] = {}
        self.walls: dict[str, object] = {}

    async def complete(self, *, system, messages, tools, **_kw):  # type: ignore[override]
        task = next(str(m.content or "") for m in messages if m.role == "user")
        step = self.steps.get(task, 0)
        self.steps[task] = step + 1
        self.walls[task] = wall.current()
        # A goal's first try: its task ends with the list's standing
        # instruction and carries no checkpoint yet.
        first_try = task.rstrip().endswith(LIST_INSTRUCTION) and PROGRESS_TITLE not in task
        if step == 0 and first_try:
            return LLMResponse(tool_calls=[ToolCall("c1", "worklist_add", {"items": [self.item]})],
                               finish_reason="tool_use")
        if step == 0:
            return LLMResponse(tool_calls=[
                ToolCall("c2", "work_history", {"client": SECOND}),
                ToolCall("c3", "work_history", {"client": FIRST}),
            ], finish_reason="tool_use")
        return LLMResponse(text=self.report if first_try else DONE, finish_reason="stop",
                           usage={"input_tokens": 900, "output_tokens": 40})


def _desk(tmp_path, model: _Worker):
    """A scratch daemon with two confirmed clients, each with one piece of
    earlier work (a chat in its own folder, one file), on the real record."""
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    p.providers.register("mock", lambda *_a, **_kw: model)
    for cid, name, work, doc in ((FIRST_ID, FIRST, FIRST_WORK, "brochure.pdf"),
                                 (SECOND_ID, SECOND, SECOND_WORK, "logo-final.png")):
        folder = tmp_path / "work" / name
        folder.mkdir(parents=True)
        messages = [{"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "done", "documents": [str(folder / doc)]}]
        with session_scope(p.engine) as db:
            db.add(WorkClient(id=cid, name=name, name_key=names.name_key(name),
                              signature=names.signature(name), status=CLIENT_CONFIRMED))
            db.add(WorkClientFolder(folder_key=keys.folder_key(keys.home_folder(str(folder))),
                                    client_id=cid, folder=str(folder)))
            db.add(ChatThreadRecord(title=work, messages_json=json.dumps(messages),
                                    setup_json=json.dumps({"workspace_dir": str(folder)})))
            db.commit()
    store.bump_version()
    work_map(p.engine, p.config.home).refresh(force=True)
    return app, p


def _lookups(p, sid: str) -> dict[str, ToolInvocation]:
    """The try's own recorded ``work_history`` calls, by the client asked."""
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.session_id == sid)))
    out = {}
    for r in rows:
        if r.tool == "work_history":
            out[json.loads(r.args_json or "{}").get("client")] = r
    return out


def _stop(p) -> None:
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


@pytest.mark.parametrize("where", ["a list item", "the previous report"])
def test_a_client_only_the_model_named_is_refused_to_a_goals_try(tmp_path, where):
    model = (_Worker(item=f"Ask {SECOND} for the logo files") if where == "a list item"
             else _Worker(item="Ask for the logo files", report=f"{SECOND} still has to send the logo."))
    app, p = _desk(tmp_path, model)
    try:
        r = TestClient(app).post("/goals", json={"name": "brochure", "contract_text": CONTRACT,
                                                 "budget": {"max_dollars": 5}})
        assert r.status_code == 200, r.text
        goal_id = r.json()["goal"]["id"]
        sids = []
        for _ in range(2):
            result = asyncio.run(p.goal_engine.run_iteration(goal_id))
            assert result.get("ok") and result.get("session_id"), result
            sids.append(result["session_id"])
        with session_scope(p.engine) as db:
            later = db.get(SessionRow, sids[1])
            task, shown = later.task, shown_task_of(later)

        # THE TRY IS STILL TOLD it: the second client's name is in its task
        # (what a model wrote), never in its goal's own words.
        assert SECOND in task and task in model.walls, task
        assert FIRST in shown and SECOND not in shown, shown

        # THE REAL WALL of the try names the owner's client only.
        assert frozenset(model.walls[task].named) == {FIRST_ID}, model.walls[task]

        # Recorded on the try's own calls: the second client REFUSED (the
        # tool's own refusal), the first read exactly as before.
        calls = _lookups(p, sids[1])
        assert set(calls) == {FIRST, SECOND}, calls
        refused, read = calls[SECOND], calls[FIRST]
        assert refused.output == NAME_THE_CLIENT, refused.output
        assert SECOND_WORK not in refused.output and "logo-final.png" not in refused.output
        assert read.ok and FIRST_WORK in read.output and NAME_THE_CLIENT not in read.output, read.output
        for row in calls.values():
            assert SECOND_WORK not in row.output and "logo-final.png" not in row.output, row.output
    finally:
        _stop(p)


def test_a_try_in_a_clients_own_folder_is_told_that_clients_work(tmp_path):
    """The Handbook's other half (H-3, the last review): a goal started in a
    project whose folder is a confirmed client's runs IN that folder
    (``orchestrator.create_session``'s project branch), and the folder rule
    tells its try that client's earlier work although the goal's own words
    never name it, as a chat in that folder is told it. A second client named
    only in a list item a model wrote is still refused, and the refusal is
    recorded on the try's own call."""
    model = _Worker(item=f"Ask {SECOND} for the logo files")
    app, p = _desk(tmp_path, model)
    folder = tmp_path / "work" / FIRST
    try:
        client = TestClient(app)
        r = client.post("/projects", json={"name": "Brochures", "root": str(folder)})
        assert r.status_code == 200, r.text
        words = "Gather the brochure files."
        r = client.post("/goals", json={"name": "brochure", "contract_text": words,
                                        "project_id": r.json()["id"], "budget": {"max_dollars": 5}})
        assert r.status_code == 200, r.text
        goal_id = r.json()["goal"]["id"]
        sids = []
        for _ in range(2):
            result = asyncio.run(p.goal_engine.run_iteration(goal_id))
            assert result.get("ok") and result.get("session_id"), result
            sids.append(result["session_id"])
        with session_scope(p.engine) as db:
            later = db.get(SessionRow, sids[1])
            task, shown, ws = later.task, shown_task_of(later), str(later.workspace_path or "")

        # It works IN the client's own folder, and its goal's words name no
        # client; the second client is only in what a model wrote.
        assert keys.folder_key(keys.home_folder(ws)) == keys.folder_key(keys.home_folder(str(folder))), ws
        assert FIRST not in shown and SECOND not in shown and SECOND in task, (shown, task)

        # THE REAL WALL of the try: the folder's client is its own; no client
        # is named (the list item names nobody the owner's words did not).
        seen = model.walls[task]
        assert seen.ok and seen.owner == f"client:{FIRST_ID}", seen
        assert frozenset(seen.named) == frozenset(), seen

        # Recorded on the try's own calls: the folder's client READ, the
        # client only a model named REFUSED in the tool's own words.
        calls = _lookups(p, sids[1])
        assert set(calls) == {FIRST, SECOND}, calls
        read, refused = calls[FIRST], calls[SECOND]
        assert read.ok and FIRST_WORK in read.output and NAME_THE_CLIENT not in read.output, read.output
        assert refused.output == NAME_THE_CLIENT, refused.output
        for row in calls.values():
            assert SECOND_WORK not in row.output and "logo-final.png" not in row.output, row.output
    finally:
        _stop(p)


@pytest.mark.parametrize("origin", ["chat", None])
def test_a_run_that_is_not_a_goals_try_reads_its_whole_task_as_before(tmp_path, origin):
    """The control: the same words on a run that is not a goal's try (the
    owner's own hand-off, or a run with no origin) name both clients, even
    with the list block's heading in the task: the wall only ever narrows,
    and only for a goal's try."""
    model = _Worker()
    app, p = _desk(tmp_path, model)
    try:
        task = f"{CONTRACT}\n\n{LIST_TITLE}\n\n- Ask {SECOND} for the logo files"
        orch = p.goal_engine.orch

        async def _go():
            s = await orch.create_session(task, AgentType.BUILDER, origin=origin)
            await asyncio.wait_for(orch.run_session(s.id), timeout=120)
            return s.id

        sid = asyncio.run(_go())
        assert frozenset(model.walls[task].named) == {FIRST_ID, SECOND_ID}, model.walls[task]
        calls = _lookups(p, sid)
        assert set(calls) == {FIRST, SECOND}, calls
        assert SECOND_WORK in calls[SECOND].output, calls[SECOND].output
        assert FIRST_WORK in calls[FIRST].output, calls[FIRST].output
    finally:
        _stop(p)
