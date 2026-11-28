"""The intelligence plan, release 12: a model that holds little gets shorter
instructions, and only such a model.

"Holds little" is release 9's measurement, never a guess: the HOLD probe
bracketed the model (a larger made-up text really failed) at a size under
``chat_prompt.SHORT_BELOW_CHARS``. Then three optional parts are worded
shorter (the drafts fence, the charts fence, the lookup's brief) and EVERY
other byte the model is sent is what it would have been sent anyway: who it
is, where it runs, who it works for, the browser's untrusted fence, Local
only, low trust, the app's block markers, the tools.

Through both real lanes, the real router-facing code and the real envelope
store; only the model is a stand-in. The date is an injected clock.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from iron_jarvis.context import prefix as P
from iron_jarvis.core.trust import LOW_TRUST_PROMPT
from iron_jarvis.daemon import chat_prompt as CP
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.envelope.profile import CapabilityProfile
from iron_jarvis.envelope.store import save_profile
from tests._fakes import prompt_lanes as PL
from tests._fakes.sent import beside

SMALL = ("ollama", "qwen3:4b")


def _measured(holds: int, more: int = 0, fields=("holds_chars", "holds_more")) -> CapabilityProfile:
    return CapabilityProfile(
        model_id=SMALL[1], provider=SMALL[0], source="probed",
        probed_at=datetime(2026, 11, 20, tzinfo=timezone.utc).isoformat(),
        holds_chars=holds, holds_more=more, measured_fields=list(fields),
        tool_protocols={"native": 0.97},
    )


# --------------------------------------------------------------------------- #
# Who gets it
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "profile, little",
    [
        (None, False),  # nothing known
        (CapabilityProfile(model_id="m", provider="ollama"), False),  # never measured
        (_measured(12_000, fields=()), False),  # a number without its measurement
        (_measured(12_000, more=1), False),  # "at least 12,000": not proven little
        (_measured(12_000), True),  # bracketed under the line
        (_measured(CP.SHORT_BELOW_CHARS - 1), True),
        (_measured(CP.SHORT_BELOW_CHARS), False),  # at the line: holds enough
        (_measured(64_000), False),
        (_measured(0), False),  # read nothing back: the probe clears the field, never 0
    ],
)
def test_only_a_model_measured_as_holding_little_gets_the_short_variant(profile, little):
    assert CP.holds_little_profile(profile) is little


def test_the_line_is_the_cards_five_pages():
    """Short exactly for the models the Model servers card shows as holding
    "about 5 pages" or fewer."""
    from iron_jarvis.envelope.plain import plain_lines

    for holds in (8_000, 12_000, CP.SHORT_BELOW_CHARS - 1, CP.SHORT_BELOW_CHARS, 20_000):
        said = [ln for ln in plain_lines(_measured(holds)) if ln.startswith("Holds about")]
        pages = int(said[0].split()[2])
        assert CP.holds_little_profile(_measured(holds)) is (pages <= 5), (holds, said)


def test_a_cloud_or_demo_model_is_never_measured_so_never_short(tmp_path):
    from iron_jarvis.platform import build_platform

    platform = build_platform(str(tmp_path / "home"))
    for provider, model in (("anthropic", "claude-sonnet-4-5"), ("mock", "mock"), ("openai", "gpt-5"), ("", "")):
        assert CP.holds_little(platform, provider, model) is False
    # A local model nothing measured keeps today's prompt.
    assert CP.holds_little(platform, *SMALL) is False
    save_profile(platform.config.home, _measured(12_000))
    assert CP.holds_little(platform, *SMALL) is True
    # A broken reader is today's prompt, never a crash.
    platform.providers.capability_profile = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    assert CP.holds_little(platform, *SMALL) is False


# --------------------------------------------------------------------------- #
# What it keeps
# --------------------------------------------------------------------------- #
def test_every_sentence_the_short_variant_keeps_is_true_and_the_trust_rules_stay_whole():
    long_cap = CT.CAPABILITY_BLOCK
    short_cap = CP.capability_short(long_cap)
    assert len(short_cap) < len(long_cap) - 400
    # Every line kept is a line of the long brief, but the first, which says
    # the long first line's fact without its list.
    first = long_cap.split("\n")[1]
    assert first.startswith("Iron Jarvis can do more than the tools you hold right now.")
    assert "are not among your tools until they are needed" in first
    assert short_cap.split("\n")[1] == CP.CAPABILITY_FIRST_SHORT
    for line in short_cap.split("\n"):
        if line != CP.CAPABILITY_FIRST_SHORT:
            assert line in long_cap.split("\n"), line
    # The trust rule and the approval-card sentence are kept whole.
    assert "Words alone change nothing in Iron Jarvis." in short_cap
    assert "which show the user an approval card when you call them" in short_cap
    assert "none of these is a workflow_draft" in short_cap
    # The two fences keep what the dashboard draws and what the user relies on.
    assert "```email" in CP.DRAFT_SHORT and "Subject: ..." in CP.DRAFT_SHORT
    assert "never use it for anything else" in CP.DRAFT_SHORT
    assert "```chart" in CP.CHART_SHORT and '"series": [{"name": "...", "values": [...]}]' in CP.CHART_SHORT
    assert "never invented" in CP.CHART_SHORT
    assert len(CP.DRAFT_SHORT) < len(CT.DRAFT_BLOCK) and len(CP.CHART_SHORT) < len(CT.CHART_BLOCK)


def _long_again(system: str) -> str:
    """The short system prompt with the three short parts put back long."""
    return (
        system.replace(CP.DRAFT_SHORT, CT.DRAFT_BLOCK)
        .replace(CP.CHART_SHORT, CT.CHART_BLOCK)
        .replace(CP.capability_short(CT.CAPABILITY_BLOCK), CT.CAPABILITY_BLOCK)
    )


#: Kinds of turn run for a small local model, short and not.
SHORT_KINDS = ("local_model", "local_only", "lookup_on", "browser", "phone", "attachment", "skill", "project")


async def _run(tmp_path, monkeypatch, name: str, lane: str, holds: int) -> dict:
    tmp = tmp_path / f"{lane}-{name}-{holds}"
    tmp.mkdir(parents=True, exist_ok=True)
    world = PL._world(tmp, monkeypatch)
    save_profile(world.platform.config.home, _measured(holds))
    kind = dict(PL.KINDS[name])
    kind["who"] = SMALL
    monkeypatch.setitem(PL.KINDS, f"small_{name}", kind)
    got = await PL.run_kind(world, monkeypatch, f"small_{name}", lane)
    assert not got["errors"], got["errors"]
    return PL.normalise(got, tmp)


@pytest.mark.parametrize("lane", PL.LANES)
@pytest.mark.parametrize("name", SHORT_KINDS)
async def test_a_small_model_gets_three_parts_shorter_and_every_other_byte_unchanged(tmp_path, monkeypatch, lane, name):
    small = await _run(tmp_path, monkeypatch, name, lane, 12_000)
    large = await _run(tmp_path, monkeypatch, name, lane, 64_000)
    assert len(small["calls"]) == len(large["calls"])
    for s, g in zip(small["calls"], large["calls"]):
        # Shorter, and the ONLY difference is the three short parts.
        assert CP.DRAFT_SHORT in s["system"] and CT.DRAFT_BLOCK not in s["system"]
        assert CP.CHART_SHORT in s["system"] and CT.CHART_BLOCK not in s["system"]
        assert len(s["system"]) < len(g["system"])
        assert _long_again(s["system"]) == g["system"]
        # The tools, the messages and what rides beside the newest message
        # are the same bytes.
        assert s["specs"] == g["specs"]
        assert s["messages"] == g["messages"]
        # The trust parts are there.
        assert s["system"].startswith("You are Iron Jarvis")
        assert "# Environment" in s["system"] and "I keep the books for a bakery." in s["system"]
        assert "# What the app adds to a message" in s["system"]
        text = beside([(m["role"], m["content"]) for m in s["messages"]])
        assert text.startswith("\n\n" + P.ONCE_TOP) and P.ONCE_BOTTOM in text
    if name == "lookup_on":
        assert CP.capability_short(CT.CAPABILITY_BLOCK) in small["calls"][0]["system"]
    if name == "phone":
        assert LOW_TRUST_PROMPT in small["calls"][0]["system"]
    if name == "browser":
        assert CT.BROWSER_UNTRUSTED_LINE in small["calls"][0]["system"]


async def test_a_coding_session_is_not_touched_by_the_short_variant(tmp_path, monkeypatch):
    """A coding session has its own parts list (a folder can replace them);
    it never carried the fences or the lookup's brief, so it sends the same
    bytes whatever the model holds."""
    for lane in PL.LANES:
        small = await _run(tmp_path, monkeypatch, "code_auto", lane, 12_000)
        large = await _run(tmp_path, monkeypatch, "code_auto", lane, 64_000)
        assert small["calls"] == large["calls"]


async def test_both_lanes_send_the_same_short_prompt(tmp_path, monkeypatch):
    post = await _run(tmp_path, monkeypatch, "lookup_on", "post", 12_000)
    stream = await _run(tmp_path, monkeypatch, "lookup_on", "stream", 12_000)
    assert post["calls"][0]["system"] == stream["calls"][0]["system"]
    assert post["calls"][0]["messages"] == stream["calls"][0]["messages"]
