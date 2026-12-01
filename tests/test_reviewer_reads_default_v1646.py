"""v1.646.0: the reviewer's two short reads are ON BY DEFAULT for a local
model's coding work (``Config.reviewer_reads``), without "Hand work to my
team first".

Why: the reads (``harness/plan_read``, ``harness/change_read``) took a local
model from 128 to 139 of 144 coding jobs at about 6,000 tokens of the
reviewer's account a job, and they sat behind a setting that is off by
default and does much more. On the owner's own app they never ran. The owner
chose "on by default" (2026-12-01).

The switch alone never starts a review HELPER and never tells the model
about the team. Through the real lanes; only the models are scripted
(``test_plan_read_v1612``'s world). ``LOCAL`` stays on this network;
``PLANNER`` and ``CLOUD`` do not.
"""

from __future__ import annotations

import pytest

from iron_jarvis.core.config import Config
from iron_jarvis.harness import finish as F
from iron_jarvis.harness import plan_read as PR
from iron_jarvis.settings import schema

from tests import test_team_review_finish_v1401 as T
from tests.test_change_read_v1618 import REPORT, change_calls, helper_calls, note_of
from tests.test_plan_read_v1612 import main_calls, plan_calls, work, world  # noqa: F401 - `world` is a fixture
from tests.test_team_review_finish_v1401 import CLOUD, LOCAL, PLANNER, body, post, reviewer, stream

pytestmark = pytest.mark.asyncio


@pytest.fixture
def off_team_first(world):  # noqa: F811
    """The owner's own setup: a reviewer in the cloud, team-first OFF."""
    world.p.config.team_first = False
    reviewer(world.p, "opus", who=CLOUD)
    return world


def _nothing_was_reviewed(w, done) -> None:
    assert not plan_calls(w) and not change_calls(w) and not helper_calls(w)
    assert not T.helper_sessions(w.p)
    assert "review" not in done["finish"] and "plan_read" not in done["finish"]
    assert "read the plan" not in done["reply"]


async def test_it_is_a_setting_and_it_is_on():
    assert Config.model_fields["reviewer_reads"].default is True
    d = schema.get("reviewer_reads")
    assert d is not None and d.type == "bool" and d.section == "Model team"
    assert "one short call each" in d.help and "6,000 tokens each time" in d.help


@pytest.mark.parametrize("lane", [stream, post], ids=["stream", "post"])
async def test_a_local_models_job_gets_both_reads_with_team_first_off(off_team_first, lane):
    w = off_team_first
    assert w.p.config.reviewer_reads is True and w.p.config.team_first is False
    work(w)
    w.plan = ["app.py: the request says X is 2."]
    w.change = [REPORT]
    out = await lane(w.p, body(w.ws, who=LOCAL))
    done = out["done"] if lane is stream else out
    # Both reads, one call each, on the reviewer's model; no helper at all
    # (the POST lane has no helper door in its gate, and needs none).
    assert [(c["provider"], c["model"]) for c in plan_calls(w)] == [CLOUD]
    assert [(c["provider"], c["model"]) for c in change_calls(w)] == [CLOUD]
    assert not helper_calls(w) and not T.helper_sessions(w.p)
    assert not [r for r in T.ledger(w.p) if r.tool == "delegate"]
    assert done["finish"]["plan_read"]["state"] == "notes"
    assert done["finish"]["review"]["verdict"] == "changes_needed" and done["finish"]["review"]["calls"] == 1
    assert "## A review by your team" in note_of(w)
    # The model was told nothing about a team: that is "Hand work to my team first".
    assert not any("Work as a team" in c["system"] for c in main_calls(w))


@pytest.mark.parametrize("session, rev, why", [
    (PLANNER, CLOUD, "the work was done by a model in the cloud"),
    (LOCAL, ("ollama", "llama3.3:8b"), "the reviewer is on this network too"),
])
async def test_any_other_pairing_is_left_exactly_alone_and_never_gets_a_helper(world, session, rev, why):  # noqa: F811
    world.p.config.team_first = False
    reviewer(world.p, "rev", who=rev)
    work(world)
    out = await stream(world.p, body(world.ws, who=session))
    _nothing_was_reviewed(world, out["done"])


async def test_switched_off_nothing_is_read(off_team_first):
    w = off_team_first
    w.p.config.reviewer_reads = False
    work(w)
    out = await stream(w.p, body(w.ws, who=LOCAL))
    _nothing_was_reviewed(w, out["done"])


async def test_a_low_trust_reply_hands_nothing_out_and_says_nothing(off_team_first):
    w = off_team_first
    work(w)
    out = await stream(w.p, body(w.ws, who=LOCAL), trust="low", trust_reason="a test")
    _nothing_was_reviewed(w, out["done"])


async def test_a_folder_that_turned_reviews_off_gets_none(off_team_first):
    w = off_team_first
    hd = w.ws / ".ironjarvis" / "harness"
    hd.mkdir(parents=True)
    (hd / "finish.toml").write_text("review = false\n", encoding="utf-8")
    work(w)
    out = await stream(w.p, body(w.ws, who=LOCAL))
    _nothing_was_reviewed(w, out["done"])


async def test_no_member_with_the_review_role_is_nothing(world):  # noqa: F811
    world.p.config.team_first = False
    reviewer(world.p, "coder", who=CLOUD, roles=("code",))
    work(world)
    out = await stream(world.p, body(world.ws, who=LOCAL))
    _nothing_was_reviewed(world, out["done"])


async def test_local_only_never_reaches_the_cloud_reviewer(off_team_first):
    w = off_team_first
    work(w)
    out = await stream(w.p, body(w.ws, who=LOCAL, local_only=True))
    assert {c["provider"] for c in w.calls} == {LOCAL[0]}
    _nothing_was_reviewed(w, out["done"])


async def test_with_team_first_on_everything_is_as_it_was(world):  # noqa: F811
    """The wider setting still decides for itself: a cloud session gets its
    plan read and the HELPER review, whatever the new switch says."""
    world.p.config.reviewer_reads = False
    reviewer(world.p, "rev")  # LOCAL reviewer, PLANNER (cloud) session, team-first on
    work(world)
    out = await stream(world.p, body(world.ws))
    assert len(plan_calls(world)) == 1 and not change_calls(world)
    assert len(T.helper_sessions(world.p)) == 1
    assert out["done"]["finish"]["review"]["state"] == "done"
    assert PR.PLAN_READ_RULES and F.REVIEW_TOOL
