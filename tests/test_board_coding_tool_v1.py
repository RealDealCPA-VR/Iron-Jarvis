"""24-a (R3.6): the board's Coding view can be asked for in chat.

``coding_board`` (``settings/records_build``) answers "what is working on my
code right now?" by lane with counts, from the SAME reading the page shows
(``harness/board.cards``), never a coding tool's words. It only reads.

Pinned:
* a question about coding work arms it in both chat lanes (it is a reader:
  allow tier, a question keeps it); a board of directors, a whiteboard or "my
  code is working" arms nothing; the pattern is linear;
* through the real registry tool: the answer names every lane with its count
  and each card's title and why; ``folder`` keeps one folder; a network
  folder is refused by its text;
* its tier is "allow" in both tables.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

from iron_jarvis.core.config import default_permissions
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness import sessions as HS
from iron_jarvis.settings import records as R
from iron_jarvis.settings import records_build as RB
from tests.test_records_projects_v14350 import _lanes

QUESTIONS = [
    "what is working on my code right now?",
    "which coding sessions need me?",
    "show me the coding board",
    "anything ready to review in my repo?",
    "what got merged in my code this week?",
    "is any of my coding work stuck?",
    "list the coding sessions that are waiting on me",
    "what's on the board's coding view?",
]
NEAR_MISSES = [
    "the board meeting is at 5",
    "my code is working",
    "what is on my whiteboard?",
    "add a board member to the minutes",
    "what is working in the garden",
    "which emails need me today?",
]


@pytest.fixture(scope="module")
def d(tmp_path_factory):
    app = create_app(str(tmp_path_factory.mktemp("board") / "home"))
    return SimpleNamespace(platform=app.state.platform)


def test_a_question_arms_the_reader_in_both_lanes_and_a_near_miss_arms_nothing(d):
    bad = []
    from iron_jarvis.daemon import chat_turn as CT

    for text in QUESTIONS:
        _armed, ask = _lanes(d, text)
        if "coding_board" not in set(ask):
            bad.append(("stream lane", text))
        # The POST lane arms its record tools through its own seam.
        if "coding_board" not in CT.post_record_tools(d, text, []):
            bad.append(("POST lane", text))
    for text in NEAR_MISSES:
        armed, ask = _lanes(d, text)
        if "coding_board" in set(armed) | set(ask) | set(CT.post_record_tools(d, text, [])):
            bad.append(("near miss", text))
    assert bad == []


def test_the_pattern_is_linear():
    code = textwrap.dedent(
        """
        from iron_jarvis.settings.records_build import build_tools_for
        N = 40_000
        for c in ("what " + "x " * N + "working on my code", "which" + " " * N + "coding sessions need me",
                  "show " * 8000 + "the coding board", "code " * 8000 + "ready to review"):
            build_tools_for(c)
        print("ok")
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "ok", out.stderr


def test_its_tier_is_allow_in_every_table():
    assert RB.TIERS["coding_board"] == "allow"
    assert R.RECORD_TOOL_TIERS["coding_board"] == "allow"
    assert default_permissions()["coding_board"] == "allow"
    assert "coding_board" in RB.READERS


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


@pytest.mark.asyncio
async def test_the_tool_answers_by_lane_with_counts_from_the_records(tmp_path):
    BD.forget_cache()
    p = create_app(str(tmp_path / "home")).state.platform
    a, b = tmp_path / "shop", tmp_path / "blog"
    a.mkdir()
    b.mkdir()
    _passed(p.engine, str(a), "Fix the cart")
    _passed(p.engine, str(b), "New post layout")
    tool = next(t for t in RB.build_record_tools(p) if t.name == "coding_board")
    got = await tool.execute({}, None)
    assert got.ok
    assert "Queued 0, Working 0, Needs you 0, Ready to review 2, Merged 0" in got.output
    assert '"Fix the cart" (shop): Its tests passed. Not merged yet.' in got.output
    assert got.data["counts"]["ready"] == 2
    one = await tool.execute({"folder": str(a)}, None)
    assert one.ok and "Ready to review 1" in one.output and "New post layout" not in one.output
    refused = await tool.execute({"folder": "\\\\server\\share\\code"}, None)
    assert not refused.ok


@pytest.mark.asyncio
async def test_an_empty_board_says_so(tmp_path):
    BD.forget_cache()
    p = create_app(str(tmp_path / "home")).state.platform
    tool = next(t for t in RB.build_record_tools(p) if t.name == "coding_board")
    got = await tool.execute({}, None)
    assert got.ok and got.output.startswith("Nothing is on the board's Coding view")
