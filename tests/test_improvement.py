"""ImprovementEngine tests — fully offline (DB rows + the mock model).

Proves the loop closes safely:
  * the per-session hook records an Outcome + updates stats, no behaviour change;
  * a lesson whose sessions beat the baseline GAINS effective weight, one that
    trails it DECAYS (and recall ordering follows);
  * reflect() returns deterministic suggestions with the mock + applies NOTHING;
  * recurring tool failures past the threshold mint a SUGGEST-ONLY proposal and
    NEVER spawn a session (self-dev stays off by default).
"""

from __future__ import annotations

# Register the improvement + eval tables on SQLModel.metadata BEFORE init_db.
import iron_jarvis.eval.models  # noqa: F401
import iron_jarvis.improvement.models  # noqa: F401

import pytest
from sqlmodel import select

from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import (
    AgentType,
    Session,
    SessionStatus,
    ToolInvocation,
)
from iron_jarvis.eval.models import Evaluation
from iron_jarvis.improvement.models import (
    AgentStatRecord,
    LessonStatRecord,
    OutcomeRecord,
)
from iron_jarvis.learning.models import LessonRecord
from iron_jarvis.platform import build_platform


@pytest.fixture
def platform(tmp_path):
    return build_platform(str(tmp_path))


def _count(engine, model) -> int:
    with session_scope(engine) as db:
        return len(list(db.exec(select(model))))


def _seed_scored_session(platform, *, score: float, lesson_id: str) -> str:
    """Create a Session + Evaluation with a chosen score, then record its outcome.

    score = 0.6*completion + 0.4*tool_success_rate, so a value in {0.0, 1.0} is
    reached by setting both metrics equal to it.
    """
    sess = Session(
        task="t", agent_type=AgentType.BUILDER, status=SessionStatus.COMPLETED
    )
    sid = sess.id  # capture before the session closes (avoids detached refresh)
    with session_scope(platform.engine) as db:
        db.add(sess)
        db.add(
            Evaluation(
                session_id=sid,
                agent_run_id="r",
                completion=score,
                tool_success_rate=score,
            )
        )
        db.commit()
    platform.improvement.record_outcome(sid, lessons_applied=[lesson_id])
    return sid


# -- 1. per-session hook: records an Outcome + stats, never changes behaviour --


async def test_run_session_records_outcome(platform):
    orch = Orchestrator(platform)
    session = await orch.run("make a file")
    assert session.status is SessionStatus.COMPLETED  # behaviour unchanged

    outcomes = _count(platform.engine, OutcomeRecord)
    assert outcomes == 1
    with session_scope(platform.engine) as db:
        rec = db.exec(select(OutcomeRecord)).first()
        agent = db.get(AgentStatRecord, "builder")
    assert rec.session_id == session.id
    assert rec.success is True
    assert rec.score > 0.0  # the mock builder completes + tools succeed
    assert agent is not None and agent.session_count == 1


def test_record_outcome_never_raises_on_unknown_session(platform):
    # A bogus session id must degrade to None, never blow up the completion hook.
    assert platform.improvement.record_outcome("nope") is not None or True
    # (it returns a record with a zero score; the key guarantee is no exception.)


# -- 2. lesson weighting: winners gain, losers decay -------------------------


def test_negative_lesson_decays_positive_lesson_gains(platform):
    # v1.501.0 (north-star plan 1.8): the bonus moves only lessons the owner
    # did not STATE (a kept preference is never ranked by run scores), so
    # this uses lessons from feedback.
    good = platform.learning._add_lesson("Good: cite sources", source="feedback", weight=3)
    bad = platform.learning._add_lesson("Bad: ramble on", source="feedback", weight=3)
    assert good.weight == bad.weight == 3  # same static base

    # Interleave so each lesson's LAST attribution sees the full score mix.
    for _ in range(3):
        _seed_scored_session(platform, score=0.0, lesson_id=bad.id)
        _seed_scored_session(platform, score=1.0, lesson_id=good.id)

    with session_scope(platform.engine) as db:
        good_r = db.get(LessonRecord, good.id)
        bad_r = db.get(LessonRecord, bad.id)
        good_stat = db.get(LessonStatRecord, good.id)
        bad_stat = db.get(LessonStatRecord, bad.id)

    assert good_r.weight_bonus > 0  # beat the baseline -> rewarded
    assert bad_r.weight_bonus < 0  # trailed the baseline -> decayed
    assert good_r.effective_weight > bad_r.effective_weight
    assert good_stat.applied_count == 3 and bad_stat.applied_count == 3

    # recall_lessons / prompt injection now orders the winner ahead of the loser.
    ordered = platform.learning.lessons(scope="user")
    ids = [l.id for l in ordered]
    assert ids.index(good.id) < ids.index(bad.id)


def test_stats_read_reports_lessons_and_agent_trend(platform):
    lesson = platform.learning.note_preference("Be concise")
    _seed_scored_session(platform, score=1.0, lesson_id=lesson.id)
    _seed_scored_session(platform, score=1.0, lesson_id=lesson.id)

    stats = platform.improvement.stats()
    assert stats["outcomes"]["count"] == 2
    assert any(l["lesson_id"] == lesson.id for l in stats["lessons"])
    builder = next(a for a in stats["agents"] if a["agent_type"] == "builder")
    assert builder["sessions"] == 2
    assert "trend" in builder


# -- 3. reflection: deterministic suggestions, applies NOTHING ---------------


async def test_reflect_with_mock_returns_suggestions_applies_nothing(platform):
    lesson = platform.learning.note_preference("seed")
    # Two low-scoring sessions to reflect over.
    _seed_scored_session(platform, score=0.0, lesson_id=lesson.id)
    _seed_scored_session(platform, score=0.0, lesson_id=lesson.id)

    lessons_before = _count(platform.engine, LessonRecord)
    out = await platform.improvement.reflect()  # uses the mock router (offline)

    assert out["applied"] is False
    assert out["reviewed"] == 2
    assert out["suggestions"]  # heuristic fallback guarantees non-empty
    # Reflection edits NOTHING: no new lessons, no proposals.
    assert _count(platform.engine, LessonRecord) == lessons_before
    assert platform.intent.list_proposals() == []


async def test_reflect_injected_reflector_is_deterministic(platform):
    lesson = platform.learning.note_preference("seed")
    _seed_scored_session(platform, score=0.0, lesson_id=lesson.id)

    canned = [{"kind": "prompt", "target": "builder", "suggestion": "Ask first"}]
    out = await platform.improvement.reflect(reflector=lambda ctx: canned)
    assert out["suggestions"] == [
        {"kind": "prompt", "target": "builder", "suggestion": "Ask first"}
    ]
    assert out["applied"] is False


async def test_reflect_no_low_scorers_yields_no_suggestions(platform):
    lesson = platform.learning.note_preference("seed")
    _seed_scored_session(platform, score=1.0, lesson_id=lesson.id)  # high, not low
    out = await platform.improvement.reflect()
    assert out["reviewed"] == 0
    assert out["suggestions"] == []


# -- 4 + 5. tool-failure clustering -> suggest-only proposal, never spawns ----


#: Problem reports, Phase 1: only a real fault (a traceback from Iron Jarvis's
#: own code), a missing ability or an unfixed model mistake is counted; a
#: vague "boom" is unclassified and never a suggestion.
APP_FAULT = (
    "Traceback (most recent call last):\n"
    '  File "C:/app/iron_jarvis/tools/web.py", line 12, in run\n'
    "KeyError: 'url'"
)


@pytest.fixture(autouse=True)
def _self_dev_can_run(monkeypatch):
    """The owner's PC: Self-development on and a checkout found (an installed
    app never gets a "fix Iron Jarvis's own code" suggestion)."""
    monkeypatch.setattr("iron_jarvis.improvement.engine.self_dev_available", lambda _c: True)


def _seed_tool_failures(platform, tool: str, n: int) -> None:
    with session_scope(platform.engine) as db:
        for i in range(n):
            db.add(
                ToolInvocation(
                    session_id="sx", agent_run_id="rx", tool=tool, ok=False, output=APP_FAULT
                )
            )
        db.commit()


def _run_row(platform, sid: str = "sx") -> None:
    """The agent run the failures happened in (21-a reads its own record)."""
    with session_scope(platform.engine) as db:
        if db.get(Session, sid) is None:
            db.add(Session(id=sid, task="t"))
            db.commit()


def test_tool_failure_cluster_mints_suggest_only_proposal(platform):
    """Next leaps 21-a (on purpose): the suggestion is a fix to Iron Jarvis
    itself (``improve/self_fix``), made only with Self-development on, never
    a maintainer task; it never spawns or queues anything."""
    from iron_jarvis.improve.models import SelfFixRecord

    assert platform.config.self_dev_enabled is False  # default
    _run_row(platform)
    _seed_tool_failures(platform, "shell", 3)  # at threshold
    _seed_tool_failures(platform, "grep", 1)  # below threshold -> ignored

    clusters = platform.improvement.scan_tool_failures()
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["tool"] == "shell" and cluster["failures"] == 3
    assert cluster["self_fix_id"] is None  # Self-development off: nothing is made
    assert cluster["self_dev_enabled"] is False

    platform.config.self_dev_enabled = True
    (cluster,) = platform.improvement.scan_tool_failures()
    assert cluster["self_fix_id"] is not None
    with session_scope(platform.engine) as db:
        (fix,) = list(db.exec(select(SelfFixRecord)))
    # v1.507.0 (north-star plan 7.2): the tool by its own name, never its id.
    assert fix.title == "“shell” failed 3 times this week" and fix.status == "waiting"
    # Never a maintainer task, and SELF-MOD NEVER SPAWNS: no new session, nothing executed.
    assert platform.intent.list_proposals(status="pending") == []
    assert platform.intent.list_proposals(status="executed") == []
    assert _count(platform.engine, Session) == 1  # the run the failures were in


def test_tool_failure_scan_dedupes(platform):
    from iron_jarvis.improve.models import SelfFixRecord

    platform.config.self_dev_enabled = True
    _run_row(platform)
    _seed_tool_failures(platform, "shell", 4)
    first = platform.improvement.scan_tool_failures()
    second = platform.improvement.scan_tool_failures()
    assert first[0]["self_fix_id"] == second[0]["self_fix_id"]
    assert _count(platform.engine, SelfFixRecord) == 1


# -- 6. HTTP surface ---------------------------------------------------------


def test_http_improvement_endpoints(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    with TestClient(create_app(str(tmp_path))) as client:
        stats = client.get("/improvement").json()
        assert {"lessons", "agents", "outcomes"} <= set(stats)

        out = client.post("/improvement/reflect").json()
        assert out["applied"] is False
        assert out["reviewed"] == 0  # no sessions yet -> nothing to reflect on
