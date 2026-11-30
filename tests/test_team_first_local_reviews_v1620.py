"""v1.620.0: a planner on the user's network is not told to start reviews
when every reviewer on its team is a model that leaves the network: Iron
Jarvis hands that reviewer the plan and the finished change itself, as one
short call each (``harness/plan_read``, ``harness/change_read``).

A real-model run (2026-11-29) is why: told to "hand pieces to the team by
role: reviewing a change", a local model started a review helper on the paid
model in the middle of its work: 139,000 tokens, against 25,000 for both of
Iron Jarvis's own reads of the same job.
"""

from __future__ import annotations

from iron_jarvis.agents import model_team as MT

from tests.test_team_review_finish_v1401 import CLOUD, LOCAL, reviewer, world  # noqa: F401 - a fixture

REVIEW_PIECE = "reviewing a change (role:review)"


def test_a_local_planner_with_only_cloud_reviewers_is_told_not_to_start_a_review(world):
    reviewer(world.p, "sonnet", who=CLOUD)
    section, roles = MT.team_section(world.p, team_first=True, planner_local=True)
    assert REVIEW_PIECE not in section and "Hand pieces to the team by role" not in section
    assert section.endswith(MT.TEAM_FIRST_REVIEWS_ITSELF)
    # The roles handed back are the members' own: the lanes still arm the
    # review Iron Jarvis makes itself by them.
    assert roles == ("review",)


def test_the_other_pieces_are_still_handed_out_and_the_review_sentence_closes_them(world):
    reviewer(world.p, "sonnet", who=CLOUD)
    reviewer(world.p, "coder", who=CLOUD, roles=("code", "test"))
    section, roles = MT.team_section(world.p, team_first=True, planner_local=True)
    assert REVIEW_PIECE not in section
    assert "first drafts of separate parts (role:code)" in section
    assert section.endswith(MT.TEAM_FIRST_TAIL + " " + MT.TEAM_FIRST_REVIEWS_ITSELF)
    assert set(roles) == {"code", "test", "review"}


def test_every_other_team_reads_exactly_as_before(world):
    reviewer(world.p, "sonnet", who=CLOUD)
    # A planner in the cloud: it may hand a review out, as before.
    cloud, _ = MT.team_section(world.p, team_first=True, planner_local=False)
    assert REVIEW_PIECE in cloud and MT.TEAM_FIRST_REVIEWS_ITSELF not in cloud
    assert cloud.endswith(MT.team_first_words(("review",), planner_local=False))
    # A local planner with a reviewer that is on this network too.
    reviewer(world.p, "near", who=LOCAL)
    local, _ = MT.team_section(world.p, team_first=True, planner_local=True)
    assert REVIEW_PIECE in local and MT.TEAM_FIRST_REVIEWS_ITSELF not in local
    # Team-first off: no instruction at all.
    off, roles = MT.team_section(world.p, team_first=False, planner_local=True)
    assert MT.TEAM_FIRST_LOCAL_LEAD not in off and MT.TEAM_FIRST_REVIEWS_ITSELF not in off and roles == ()


def test_the_words_alone():
    assert MT.team_first_words(("review",), planner_local=True) == MT.team_first_words(
        ("review",), planner_local=True, jarvis_reviews=False)
    assert MT.team_first_words(("review",), planner_local=True, jarvis_reviews=True) == MT.TEAM_FIRST_REVIEWS_ITSELF
    assert MT.team_first_words((), planner_local=True, jarvis_reviews=False) == ""
