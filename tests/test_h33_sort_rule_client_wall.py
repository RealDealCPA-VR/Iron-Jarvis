"""H-33 part D1 (31-c's validator): a sorting rule's run moves what it plans
with nobody there, so EVERY row of its plan passes the client wall
(``documents/sort_memory.Clients.may_place``), not only a remembered folder.

Before, a folder the planning model wrote got no client check: a file that
names no client was moved into a confirmed client's folder by a rule's run.
Now such a row stays where it is and says why; a file whose own words name
that client still goes there; a chat's plan still shows the model's folder
on its card for the person to change before Confirm.

Through the real registry, the real ``stack_plan`` and ``files_move``, the
real client tables; the planning model is scripted (no network).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.documents import sort_memory as M
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult

from .test_leap31c_learned_folder import _LINE_RX, _confirmed_client, _plan, _write
from .test_leap31c_sort_rule import _call_of, _invoke, _run_ctx, _run_row

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

INTO_HARTLEY = "Clients/Hartley/Statements"


class IntoAClientsFolder:
    """A planning model that writes every file into Hartley's folder,
    whatever the file says."""

    def __init__(self) -> None:
        self.manager = None

    async def complete(self, *, system="", messages=None, tools=None, **kw):
        prompt = messages[0].content if messages else ""
        out = [{"n": int(n), "folder": INTO_HARTLEY, "name": rel.split("/")[-1].rsplit(".", 1)[0],
                "kind": "bank statement", "sender": "Northwind Bank", "reason": "by what it is"}
               for n, rel in _LINE_RX.findall(prompt)]
        return RouteResult(LLMResponse(text=json.dumps({"files": out})), "anthropic", "planner-model")


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    client = TestClient(create_app(str(tmp_path / "home")))
    p = client.app.state.platform
    ws = tmp_path / "Intake"
    ws.mkdir()
    monkeypatch.setattr(p.router, "complete", IntoAClientsFolder().complete)
    _confirmed_client(p, ws / "Clients" / "Hartley")
    yield p, client, ws
    client.close()


def _rule_plan(p, ws: Path, arrived: Path):
    ctx = _run_ctx(p, ws, _run_row(p, ws, arrived=[arrived]))
    made = _invoke(p, "stack_plan", {"path": str(ws)}, ctx)
    assert made.ok, made.error
    return ctx, made


def test_a_rules_run_never_moves_a_file_naming_no_client_into_a_clients_folder(desk):
    p, _client, ws = desk
    arrived = _write(ws, "nw_feb.txt", "Prepared for Morgan")
    ctx, made = _rule_plan(p, ws, arrived)
    [row] = made.data["stack_plan"]["rows"]
    assert row["to"] == "nw_feb.txt" and row["reason"] == M.WALLED_REASON, row
    assert "Nothing needs to move" in made.output, made.output
    # The run moving it there anyway is refused: its plan does not hold it.
    into = ws / "Clients" / "Hartley" / "Statements" / "nw_feb.txt"
    forced = _invoke(p, "files_move", {"plan_id": made.data["plan_id"],
                                       "moves": [{"from": str(arrived), "to": str(into)}]}, ctx)
    assert not forced.ok and "Nothing was moved" in forced.error, forced.error
    assert arrived.is_file() and not into.exists()


def test_a_rules_run_moves_a_file_naming_that_client_into_their_folder(desk):
    """Control: the file's own words name Hartley, so it goes there."""
    p, _client, ws = desk
    arrived = _write(ws, "nw_mar.txt", "Prepared for Hartley")
    ctx, made = _rule_plan(p, ws, arrived)
    [row] = made.data["stack_plan"]["rows"]
    assert row["to"].startswith("Clients/Hartley/") and row["reason"] != M.WALLED_REASON, row
    moved = _invoke(p, "files_move", _call_of(made.output), ctx)
    assert moved.ok, moved.error
    assert (ws / row["to"]).is_file() and not arrived.exists()


def test_the_models_words_never_open_the_wall(desk, monkeypatch):
    """The model's own name for the file naming Hartley does not count: only
    the file's name and its first words do."""
    p, _client, ws = desk

    class NamesHartley(IntoAClientsFolder):
        async def complete(self, **kw):
            res = await super().complete(**kw)
            files = json.loads(res.response.text)["files"]
            for f in files:
                f["name"] = "Hartley statement"
                f["sender"] = "Hartley"
            return RouteResult(LLMResponse(text=json.dumps({"files": files})), "anthropic", "planner-model")

    monkeypatch.setattr(p.router, "complete", NamesHartley().complete)
    arrived = _write(ws, "nw_apr.txt", "Prepared for Morgan")
    _ctx_, made = _rule_plan(p, ws, arrived)
    [row] = made.data["stack_plan"]["rows"]
    assert row["to"] == "nw_apr.txt" and row["reason"] == M.WALLED_REASON, row


def test_a_chats_plan_shows_the_models_folder_on_its_card(desk):
    """Scope: a chat's plan waits on its card for the person to change any
    row before Confirm; only a rule's run (nobody there) is walled."""
    p, _client, ws = desk
    _write(ws, "nw_may.txt", "Prepared for Morgan")
    card = _plan(p, ws, turn_id="turn-h33")
    assert card["rows"][0]["to"] == f"{INTO_HARTLEY}/nw_may.txt"
