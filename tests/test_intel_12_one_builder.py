"""The intelligence plan, release 12: the two chat lanes' prompts are equal
BY TEST, not by comment.

Both real lanes (the POST lane, ``chat_turn.run_chat_turn``, and the stream
lane, ``chat_stream.stream_chat_turn``) are driven with the same turn, for
every kind of turn in ``tests/_fakes/prompt_lanes.KINDS``; only the model is a
stand-in, recording what it was really sent. For every kind:

* both lanes build the prompt with the ONE builder (``daemon/chat_prompt``),
  the same parts in the same order (the builder's trace);
* when both lanes hold the same tools, everything the model is sent is the
  same bytes: the system prompt, the block beside the newest message, the
  tool definitions and every message, on every model call;
* the one real difference is the stream lane's: it can show a card, so it
  may also hold tools that ASK FIRST, and then (and only then) its Tools
  section says which ones pause for approval. Its extra tools are exactly
  tools that ask first, and its extra lines exactly those approval lines.

A lane that skips a part, adds one the other does not, or words one
differently turns this red (see the release's mutation table).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from iron_jarvis.daemon import chat_prompt as CP
from tests._fakes import prompt_lanes as PL
from tests._fakes.sent import beside

#: The kinds where the stream lane, which can show a card, also holds a tool
#: that asks first (its words or a coding session's set ask for one).
ASKS_FIRST = {"auto_readers", "local_model", "code_auto", "code_claude", "code_plan"}
#: The lines only a lane that can ask says (``chat_prompt.tools_section``,
#: and the asking policy, which follows every tool that does work).
APPROVAL_LINES = ("APPROVAL-GATED:", "STRICT APPROVAL:", "ASKING:")
BOTH = [name for name, kind in PL.KINDS.items() if kind.get("lanes", PL.LANES) == PL.LANES]


@pytest.fixture()
def traces(monkeypatch):
    """Every ChatPrompt a turn builds, in order."""
    built: list[CP.ChatPrompt] = []
    real = CP.ChatPrompt.__init__

    def spy(self, *a, **kw):
        real(self, *a, **kw)
        built.append(self)

    monkeypatch.setattr(CP.ChatPrompt, "__init__", spy)
    return built


async def _both(tmp_path, monkeypatch, traces, name: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for lane in PL.LANES:
        tmp = tmp_path / f"{lane}-{name}"
        tmp.mkdir(parents=True, exist_ok=True)
        world = PL._world(tmp, monkeypatch)
        before = len(traces)
        got = await PL.run_kind(world, monkeypatch, name, lane)
        built = traces[before:]
        assert len(built) == 1, f"{lane}:{name}: {len(built)} prompts were built, not one by the builder"
        got = PL.normalise(got, tmp)
        got["trace"] = [part for part, _size in built[0].trace]
        got["sizes"] = list(built[0].trace)
        got["short"] = built[0].short
        out[lane] = got
    return out


def _names(call: dict) -> list[str]:
    return [json.loads(s).get("name") for s in call["specs"]]


@pytest.mark.parametrize("name", BOTH)
async def test_both_lanes_build_the_same_parts_and_send_the_same_bytes(tmp_path, monkeypatch, traces, name):
    got = await _both(tmp_path, monkeypatch, traces, name)
    post, stream = got["post"], got["stream"]
    assert not post["errors"] and not stream["errors"], (post["errors"], stream["errors"])
    # ONE builder, the same parts in the same order, on both lanes.
    assert post["trace"] == stream["trace"], f"{name}: the lanes built different parts"
    assert set(post["trace"]) <= set(CP.PART_NAMES)
    order = [CP.PART_NAMES.index(p) for p in post["trace"]]
    assert order == sorted(order), f"{name}: parts out of the builder's order: {post['trace']}"
    assert post["short"] is stream["short"] is False, "no model here is measured as holding little"
    assert len(post["calls"]) == len(stream["calls"]), name

    if name not in ASKS_FIRST:
        # (The parts' sizes are compared as bytes below, with each run's own
        # folder replaced: the folders' names differ in length.)
        for i, (a, b) in enumerate(zip(post["calls"], stream["calls"])):
            assert a["system"] == b["system"], f"{name} call {i}: the system prompts differ"
            assert beside(_msgs(a)) == beside(_msgs(b)), f"{name} call {i}: what rides beside the message differs"
            assert a["specs"] == b["specs"], f"{name} call {i}: the tool definitions differ"
            assert a["messages"] == b["messages"], f"{name} call {i}: the messages differ"
        return

    # The stream lane may also hold tools that ask first: ONLY those differ.
    from iron_jarvis.platform import build_platform

    platform = build_platform(str(tmp_path / "registry"))
    for a, b in zip(post["calls"], stream["calls"]):
        pa, pb = _names(a), _names(b)
        extra = [n for n in pb if n not in pa]
        assert [n for n in pb if n in pa] == pa, f"{name}: the shared tools moved"
        assert not [n for n in pa if n not in pb], f"{name}: the POST lane held a tool the stream lane did not"
        for tool in extra:
            assert _asks_first(platform, tool), f"{name}: {tool} is extra on the stream lane but does not ask first"
        if not name.startswith("code_"):
            assert a["system"] == b["system"], f"{name}: the system prompts differ"
            lines_a = beside(_msgs(a)).splitlines()
            lines_b = beside(_msgs(b)).splitlines()
            more = [ln for ln in lines_b if ln not in lines_a]
            assert lines_a == [ln for ln in lines_b if ln in lines_a], f"{name}: the shared lines moved"
            assert more and all(ln.startswith(APPROVAL_LINES) for ln in more), more


def _msgs(call: dict) -> list:
    return [(m["role"], m["content"]) for m in call["messages"]]


def _asks_first(platform: Any, tool: str) -> bool:
    """A tool the stream lane holds only because it can show a card: the
    registry's tier says it asks, or it is a coding session's own name for
    one (the dialect's spelling of shell, a helper agent, a page opener)."""
    from iron_jarvis.core.models import PermissionMode

    if tool in CODING_ASK_NAMES:
        return True
    t = platform.registry.get(tool)
    return t is not None and platform.permissions.mode_for(t.perm_key()) == PermissionMode.ASK


#: A coding session's tools that ask first, in the dialects' own spellings
#: (``harness/mode``: the stream lane ask-arms them; the POST lane can ask
#: nobody, so it never holds them).
CODING_ASK_NAMES = {
    "Bash", "Agent", "process_write", "page_screenshot", "page_open", "exit_plan_mode", "shell",
}


def test_every_part_is_filed_under_a_coding_sessions_component():
    from iron_jarvis.harness.components import COMPONENTS

    assert len(CP.PART_NAMES) == len(set(CP.PART_NAMES))
    for part in CP.PARTS:
        assert part.component in COMPONENTS, part
        assert not (part.keep and part.short), f"{part.name}: a kept part is never shortened"
    shortened = {p.name for p in CP.PARTS if p.short}
    assert shortened == {"drafts", "charts", "briefs"}
