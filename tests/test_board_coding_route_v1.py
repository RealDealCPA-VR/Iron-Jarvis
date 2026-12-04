"""24-a (R3.6): ``GET /board/coding`` — the board's Coding view through the
REAL app factory and route.

Pinned:
* the route answers the cards with their lanes and counts, read from the
  records (a passed check with changes is Ready to review);
* a repeat read with the ETag is a bodiless 304; a change is a 200 with a new
  tag (the page reads it only while on screen: an unchanged board costs no
  body);
* ``folder=`` keeps only that folder's cards;
* each kind of record is BOUNDED (``harness/board.MAX_PER_KIND``) and the
  answer says when more exist (``truncated``).

A scratch home; never the running app, a model or a coding tool.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness import sessions as HS

ORIGIN = {"Origin": "http://127.0.0.1:8788"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    BD.forget_cache()

    # The daemon's start-up backfill (scoreboard.backfill_at_start) runs off
    # the loop and notes, ONCE, every reply already on record. On a slow
    # runner it ran after a test had written its chat and took the test's
    # own ref first, so the test's SB.note answered False (tests.yml
    # 47303598424, backend (6): passed only on its retry). This file pins the
    # board route; the backfill has its own tests (test_scoreboard_backfill.py).
    async def no_backfill(platform):
        return 0

    monkeypatch.setattr(SB, "backfill_at_start", no_backfill)
    with TestClient(create_app(str(tmp_path / "home"))) as c:
        yield c


def _passed(engine, folder: str, title: str) -> str:
    row = HS.create(engine, folder, title)
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, row.id)
        r.messages_json = json.dumps([{"role": "assistant", "turnId": "t1", "content": "x",
                                       "finish": {"tests": "passed"}}])
        db.add(r)
        db.commit()
    assert SB.note(engine, session_id=row.id, ref=f"{row.id}:t1", folder=folder, surface=SB.SURFACE_CODE,
                   tool=SB.TOOL_JARVIS, checked="passed")
    return row.id


def test_the_route_answers_cards_in_lanes_and_a_304_when_nothing_changed(client, tmp_path):
    engine = client.app.state.platform.engine
    folder = tmp_path / "shop"
    folder.mkdir()
    sid = _passed(engine, str(folder), "Fix the cart")

    r1 = client.get("/board/coding", headers=ORIGIN)
    assert r1.status_code == 200, r1.text
    body = r1.json()
    assert body["counts"]["ready"] == 1
    card = next(c for c in body["cards"] if c["id"] == f"code:{sid}")
    assert card["lane"] == "ready" and card["why"] == "Its tests passed. Not merged yet."
    etag = r1.headers.get("etag")
    assert etag and etag.startswith('W/"')

    r2 = client.get("/board/coding", headers={**ORIGIN, "If-None-Match": etag})
    assert r2.status_code == 304
    assert r2.content == b""

    other = _passed(engine, str(folder), "Second one")
    r3 = client.get("/board/coding", headers={**ORIGIN, "If-None-Match": etag})
    assert r3.status_code == 200
    assert r3.headers.get("etag") != etag
    assert {c["id"] for c in r3.json()["cards"]} == {f"code:{sid}", f"code:{other}"}


def test_folder_keeps_only_that_folders_cards(client, tmp_path):
    engine = client.app.state.platform.engine
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    here = _passed(engine, str(a), "Here")
    _passed(engine, str(b), "There")
    r = client.get("/board/coding", params={"folder": str(a)}, headers=ORIGIN)
    assert r.status_code == 200
    assert [c["id"] for c in r.json()["cards"]] == [f"code:{here}"]


def test_each_kind_is_bounded(client, tmp_path, monkeypatch):
    engine = client.app.state.platform.engine
    folder = tmp_path / "many"
    folder.mkdir()
    monkeypatch.setattr(BD, "MAX_PER_KIND", 3)
    for i in range(5):
        _passed(engine, str(folder), f"Work {i}")
    body = client.get("/board/coding", headers=ORIGIN).json()
    assert body["truncated"] is True
    assert len([c for c in body["cards"] if c["kind"] == "code"]) == 3
    assert body["counts"]["ready"] == 3
