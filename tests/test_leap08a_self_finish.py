"""Leap 08-a (D-08.1): a goal made in chat FINISHES ITSELF when its checks
pass and a second model that tries to prove it is NOT done fails to; with no
real model chosen it stays open and says "Only you can mark this done".

Through the real goal engine, the real store, the real ``create_session`` and
the real ``POST /goals`` default (``goals/checker.default_verifier``). Stand-
ins: the try's run (``orchestrator.run_session``, so no model works) and the
checker's ONE call (``router.complete`` answering only the judge's brief, with
a usage the engine must bill). Pinned:

* "Done when" words become checks BY CODE (a file, words in quotes);
* checks pass and the judge does not refute: SATISFIED, ``goal.satisfied``;
* the judge refutes: not satisfied, the reason recorded;
* the checker's cost is counted against the goal's budget (and shown apart
  on the card): a judge call that crosses the budget pauses the goal;
* no real model chosen: ``manual`` — the try completes, the goal stays
  active, and its report says only the owner can mark it done; never a
  silent checks-only verdict;
* a goal made in Local only work is judged inside the Local only scope.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Project, Session, SessionStatus, ToolInvocation, UndoJournal
from iron_jarvis.goals import checker as C
from iron_jarvis.goals.engine import _JUDGE_SYSTEM, GOAL_SATISFIED, GoalEngine
from iron_jarvis.goals.store import goal_view

MODEL = "claude-haiku-test"


@pytest.fixture
def engine(platform, orchestrator):
    return GoalEngine(platform, orchestrator)


def _agent(platform, provider="anthropic", model=MODEL):
    return platform.agents_registry.register(
        "remy", "You chase supplier quotes.", ["read_file"], provider=provider, model=model
    )


def _completing_run(orchestrator, summary: str, tokens=(2000, 300)):
    async def run_session(session_id, **kw):
        with session_scope(orchestrator.p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = summary
            row.input_tokens, row.output_tokens = tokens
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    return run_session


def _agent_scope_now() -> dict:
    """The model hold and account pin of the call being made now."""
    from iron_jarvis.iron_proxy.pin import current
    from iron_jarvis.providers.hold import PROVIDER_HOLD

    return {"hold": PROVIDER_HOLD.get(), "pin": current()}


def _judge(platform, monkeypatch, verdict: str, *, usage=(1000, 100), seen=None):
    """Answer ONLY the checker's call (its exact brief); every other call
    (a real demo-model run's own) goes through to the real router."""
    real = platform.router.complete

    async def complete(**kw):
        if kw.get("system") != _JUDGE_SYSTEM:
            return await real(**kw)
        if seen is not None:
            from iron_jarvis.providers.egress import local_only_now

            seen.append({"kw": kw, "local_only": local_only_now(), **_agent_scope_now()})
        return SimpleNamespace(
            response=SimpleNamespace(
                text=f"VERDICT: {verdict} — read the record",
                usage={"input_tokens": usage[0], "output_tokens": usage[1]},
            ),
            provider="anthropic",
            model=MODEL,
        )

    monkeypatch.setattr(platform.router, "complete", complete)


def _events(platform, type_, goal_id):
    return [e for e in platform.event_bus.history if e.type == type_ and e.payload.get("goal_id") == goal_id]


def test_done_when_words_become_checks_by_code():
    assert C.derive_checks('report.md is made and it says "all quotes in"') == [
        {"files": ["report.md"]},
        {"summary_contains": ["all quotes in"]},
    ]
    assert C.derive_checks('"Q3 summary.xlsx" exists') == [{"files": ["Q3 summary.xlsx"]}]
    # Not files: a web address, a version, an abbreviation.
    assert C.derive_checks("every quote is in, see example.com, v1.2, e.g. later") == []
    # Review 4: a full path is ONE check, in quotes (Explorer's Copy as path)
    # or not; never none, never its last part alone.
    assert C.derive_checks('"C:\\Clients\\Hartley\\Q3 summary.xlsx" is made') == [
        {"files": ["C:\\Clients\\Hartley\\Q3 summary.xlsx"]}
    ]
    assert C.derive_checks("C:\\Clients\\Hartley\\Q3.xlsx is made") == [{"files": ["C:\\Clients\\Hartley\\Q3.xlsx"]}]
    assert C.derive_checks("/home/ann/quotes/report.md is made") == [{"files": ["/home/ann/quotes/report.md"]}]
    assert C.derive_checks("see https://example.com/report.pdf") == []


def test_the_default_checker_needs_a_real_model(platform):
    platform.config.default_provider = "mock"
    verifier, words = C.default_verifier(platform, 'it says "all quotes in"')
    assert verifier == {"kind": "manual"}
    assert words.startswith("Only you can mark this done")
    _agent(platform)
    verifier, words = C.default_verifier(platform, 'it says "all quotes in"', agent_name="remy")
    assert verifier == {"kind": "adversarial", "checks": [{"summary_contains": ["all quotes in"]}]}
    assert "a second model tries to prove it is not done" in words and "counted in the budget" in words


async def _chat_goal(engine, platform, done_when='its report says "all quotes in"', budget=None, **kw):
    verifier, _ = C.default_verifier(platform, done_when, agent_name=kw.get("agent_name", ""))
    return await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.",
        budget=budget or {"max_dollars": 5}, verifier=verifier, done_when=done_when, origin="chat", **kw,
    )


async def test_checks_pass_and_the_judge_does_not_refute_satisfied(engine, platform, orchestrator, monkeypatch):
    _agent(platform)
    goal = await _chat_goal(engine, platform, agent_name="remy")
    assert goal.decoded_verifier()["kind"] == "adversarial"
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "Done: all quotes in."))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["satisfied"] is True, result
    after = engine.store.get(goal.id)
    assert after.state == "satisfied"
    assert _events(platform, GOAL_SATISFIED, goal.id)
    # The checker's brief names what done means, and it ran on the try's own model.
    brief = seen[0]["kw"]["messages"][0].content
    assert 'DONE WHEN (the owner\'s words):\nits report says "all quotes in"' in brief
    assert (seen[0]["kw"]["provider"], seen[0]["kw"]["model"]) == ("anthropic", MODEL)
    spent = after.decoded_spent()
    assert spent["checker_calls"] == 1 and spent["checker_tokens"] == 1100
    assert spent["tokens"] == 2300 + 1100  # counted against the budget


async def test_a_failed_check_never_asks_the_judge(engine, platform, orchestrator, monkeypatch):
    _agent(platform)
    goal = await _chat_goal(engine, platform, agent_name="remy")
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "Chased two of five."))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)
    result = await engine.run_iteration(goal.id)
    assert result["satisfied"] is False and "all quotes in" in result["unmet"]
    assert seen == [] and engine.store.get(goal.id).decoded_spent()["checker_calls"] == 0
    assert engine.store.get(goal.id).state == "active"


async def test_the_judge_refutes_and_its_cost_still_counts(engine, platform, orchestrator, monkeypatch):
    _agent(platform)
    goal = await _chat_goal(engine, platform, agent_name="remy")
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "All quotes in, I think."))
    _judge(platform, monkeypatch, "REFUTED")
    result = await engine.run_iteration(goal.id)
    assert result["satisfied"] is False and result["unmet"].startswith("judge refuted satisfaction")
    after = engine.store.get(goal.id)
    assert after.state == "active"
    spent = after.decoded_spent()
    # $1/M in, $5/M out on the judge's 1000 + 100 tokens.
    assert spent["checker_dollars"] == pytest.approx(0.0015)
    assert spent["dollars"] >= spent["checker_dollars"]
    view = goal_view(after)
    assert view["spent"]["checker_calls"] == 1
    assert "a second model tries to prove it is not done" in view["checker_words"]


async def test_the_checkers_cost_can_reach_the_budget(engine, platform, orchestrator, monkeypatch):
    """The try alone stays under; its checker's call crosses: the goal pauses."""
    _agent(platform)
    goal = await _chat_goal(engine, platform, agent_name="remy", budget={"max_tokens": 3000})
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "all quotes in", tokens=(2000, 300)))
    _judge(platform, monkeypatch, "REFUTED", usage=(600, 200))
    result = await engine.run_iteration(goal.id)
    assert result.get("budget_reached") is True and result["state"] == "paused"
    after = engine.store.get(goal.id)
    assert after.paused_for_budget()
    assert goal_view(after)["paused_reason"] == "Budget reached: 3,100 of 3,000 tokens. Add more?"


async def test_no_real_model_stays_open_and_says_so(engine, platform, orchestrator, monkeypatch):
    from iron_jarvis.agents import chat_delivery as CD

    platform.config.default_provider = "mock"
    goal = await _chat_goal(engine, platform)
    assert goal.decoded_verifier() == {"kind": "manual", "checks": []}
    # Review: the label names the step that really exists (Mark done).
    assert goal_view(goal)["checker_words"] == (
        "Only you can mark this done. Press Mark done on Autonomy, or say it is done in chat."
    )
    assert goal_view(goal)["can_mark_done"] is True
    reports: list = []
    monkeypatch.setattr(CD, "report_target_of", lambda *a, **k: "thread_quotes")
    monkeypatch.setattr(CD, "report_to_chat", lambda p, chat, report, **k: reports.append(report) or {"ok": True})
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "all quotes in"))

    async def no_model(**kw):
        raise AssertionError("with no real model chosen, no checker call is made")

    monkeypatch.setattr(platform.router, "complete", no_model)
    for _ in range(2):
        result = await engine.run_iteration(goal.id)
        assert result["ok"] is True and result["satisfied"] is False
    assert engine.store.get(goal.id).state == "active"  # never a silent verdict
    assert reports and reports[-1]["reason"] == (
        "Only you can mark this done. Press Mark done on Autonomy, or say it is done in chat."
    )


async def test_a_local_only_goal_is_judged_local_only(engine, platform, orchestrator, monkeypatch):
    from iron_jarvis.providers import egress

    _agent(platform)
    goal = await _chat_goal(engine, platform, agent_name="remy", local_only=True)
    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: True)  # remy's model is "home"
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "all quotes in"))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)
    result = await engine.run_iteration(goal.id)
    assert result["satisfied"] is True
    assert seen and seen[0]["local_only"] is True
    with session_scope(platform.engine) as db:
        row = db.get(Session, result["session_id"])
    from iron_jarvis.scheduling.knobs import session_options

    assert session_options(row).get("local_only") is True  # every try runs Local only


def _scoped_completing_run(orchestrator, summary: str, tried: list):
    """A completing try that records the hold and pin it ran under."""
    run = _completing_run(orchestrator, summary)

    async def run_session(session_id, **kw):
        tried.append(_agent_scope_now())
        return await run(session_id, **kw)

    return run_session


async def test_a_team_members_goal_is_checked_on_its_own_held_model(engine, platform, orchestrator, monkeypatch):
    """Review: the try of a goal a model team member works on runs with the
    member's model HELD (no fallback, no failover); the checker's one call,
    billed to the goal, runs under that same hold, never outside it."""
    platform.agents_registry.register(
        "remy", "You chase supplier quotes.", ["read_file"], provider="anthropic", model=MODEL, roles=["read"],
    )
    goal = await _chat_goal(engine, platform, agent_name="remy")
    tried: list = []
    monkeypatch.setattr(orchestrator, "run_session", _scoped_completing_run(orchestrator, "Done: all quotes in.", tried))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["satisfied"] is True, result
    assert tried and tried[0]["hold"] is not None, tried  # the try is held
    assert seen, "the checker ran"
    hold = seen[0]["hold"]
    assert hold is not None, "the checker's call ran outside the member's hold"
    assert (hold.provider, hold.model, hold.who) == ("anthropic", MODEL, "member:remy")
    assert hold == tried[0]["hold"] and seen[0]["pin"] == tried[0]["pin"]
    # Outside the try, nothing is left held.
    assert _agent_scope_now() == {"hold": None, "pin": None}


async def test_an_agent_with_its_own_account_is_checked_on_that_account(engine, platform, orchestrator, monkeypatch):
    """Review (v1.424.0 D6): a custom agent that names an account of its own
    runs its try on THAT account; the checker's call runs on it too, never on
    Iron-Proxy's first free account."""
    platform.agents_registry.register(
        "scout", "You chase supplier quotes.", ["read_file"], provider="claude-cli", model="", account="c-spare",
    )
    goal = await _chat_goal(engine, platform, agent_name="scout")
    assert goal.decoded_verifier()["kind"] == "adversarial"
    tried: list = []
    monkeypatch.setattr(orchestrator, "run_session", _scoped_completing_run(orchestrator, "Done: all quotes in.", tried))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["satisfied"] is True, result
    assert tried and tried[0]["pin"] is not None and tried[0]["pin"].profile_id == "c-spare", tried
    assert seen and seen[0]["pin"] is not None, "the checker's call ran on no account of the agent's"
    assert seen[0]["pin"].profile_id == "c-spare"


async def test_a_file_an_earlier_try_made_still_counts(engine, platform, orchestrator, monkeypatch):
    """A "Done when" file made by try 1 (by the ledger; the demo model's run
    writes RESULT.md) counts at try 2, which made nothing: the check passes
    and the second model is asked again."""
    goal = await engine.create_goal(
        name="report", contract_text="Create a file summarizing the task.", budget={"max_tokens": 10_000_000},
        verifier={"kind": "adversarial", "checks": [{"files": ["RESULT.md"]}]}, done_when="RESULT.md is made",
    )
    seen: list = []
    _judge(platform, monkeypatch, "REFUTED", seen=seen)
    first = await engine.run_iteration(goal.id)  # the real demo-model run: it writes RESULT.md
    assert first["ok"] is True and len(seen) == 1, first
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, "Looked again."))
    second = await engine.run_iteration(goal.id)
    assert second["ok"] is True
    assert "expected file" not in str(second.get("unmet") or "")
    assert len(seen) == 2  # the check passed on try 1's file, so the judge ran


def _making_run(orchestrator, summary: str, *names: str):
    """A completing try that, by the ledger, made each of ``names`` inside
    its own folder: the rows a ``write_file`` call leaves (the call, its
    undo journal with the full path)."""
    done = _completing_run(orchestrator, summary)

    async def run_session(session_id, **kw):
        for name in names:
            with session_scope(orchestrator.p.engine) as db:
                row = db.get(Session, session_id)
                made = str(Path(row.workspace_path) / name)
                inv = ToolInvocation(
                    session_id=session_id, agent_run_id="run_l08a", tool="write_file", reversibility="reversible"
                )
                db.add(inv)
                db.add(UndoJournal(
                    action_id=inv.id, session_id=session_id, tool="write_file", kind="file_delete",
                    pre_inline=json.dumps({"path": made}),
                ))
                db.commit()
        return await done(session_id, **kw)

    return run_session


def _hartley_project(platform, tmp_path) -> Path:
    folder = tmp_path / "Hartley"
    folder.mkdir()
    with session_scope(platform.engine) as db:
        db.add(Project(id="project_hartley", name="Hartley", root=str(folder)))
        db.commit()
    return folder


async def test_a_done_when_file_named_in_full_counts_when_made_in_its_folder(
    engine, platform, orchestrator, monkeypatch, tmp_path
):
    """Review 4: "Done when" names the file by its full path, in quotes
    (Explorer's Copy as path). The try works in that folder (the goal's
    project) and makes the file there; the ledger names it by its name in
    the folder. The check passes and the goal ends itself, never trying on
    until its budget runs out."""
    _agent(platform)
    folder = _hartley_project(platform, tmp_path)
    target = folder / "Q3 summary.xlsx"
    goal = await _chat_goal(
        engine, platform, done_when=f'"{target}" is made', agent_name="remy", project_id="project_hartley"
    )
    assert goal.decoded_verifier()["checks"] == [{"files": [str(target)]}]
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, "Made the Q3 summary.", "Q3 summary.xlsx"))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    with session_scope(platform.engine) as db:
        row = db.get(Session, result["session_id"])
    assert Path(row.workspace_path) == folder, "the try worked in the goal's folder"
    assert "expected file" not in str(result.get("unmet") or ""), result
    assert result["satisfied"] is True, result
    assert engine.store.get(goal.id).state == "satisfied"
    # The second model is told the folder the ledger's names are in.
    brief = seen[0]["kw"]["messages"][0].content
    assert f"the try's folder (a file named above without a folder is in it): {folder}" in brief


async def test_a_file_the_owner_undid_no_longer_counts(engine, platform, orchestrator, monkeypatch, tmp_path):
    """Review 4: try 1 made the "Done when" file and the owner undid it. At
    try 2 (which made nothing) it no longer counts: the check fails and the
    second model is not asked."""
    _agent(platform)
    _hartley_project(platform, tmp_path)
    goal = await _chat_goal(
        engine, platform, done_when="report.md is made", agent_name="remy", project_id="project_hartley"
    )
    seen: list = []
    _judge(platform, monkeypatch, "REFUTED", seen=seen)
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, "Wrote the report.", "report.md"))
    first = await engine.run_iteration(goal.id)
    assert first["ok"] is True and len(seen) == 1, first  # the file counted at try 1
    with session_scope(platform.engine) as db:
        (inv,) = db.exec(select(ToolInvocation).where(ToolInvocation.session_id == first["session_id"]))
        inv.undone_at = datetime.now(timezone.utc)  # the owner pressed Undo on it
        db.add(inv)
        db.commit()
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, "Looked again."))

    second = await engine.run_iteration(goal.id)

    assert second["ok"] is True and second["satisfied"] is False
    assert str(second.get("unmet") or "").startswith("expected file 'report.md' was not found"), second
    assert len(seen) == 1, "a failed check never asks the second model"


def test_an_unquoted_file_name_counts_by_the_owners_own_words():
    """Review 5: without quotes the code cannot tell where a file's name
    starts ("Q3 summary.xlsx" or "summary.xlsx"), so the check lists each
    name the owner's own words give, ending at the file name: any ONE of them
    counts, nothing else. A full path names its one file; a product name with
    a dot is no file; quotes name it exactly. The card says which names."""
    q3 = [{"files": ["Q3 summary.xlsx"], "any_of": ["Q3 summary.xlsx", "summary.xlsx"]}]
    assert C.derive_checks("Q3 summary.xlsx is made") == q3
    # Joining words and "the file" are where a name cannot start.
    assert C.derive_checks("the tests pass and the file Q3 summary.xlsx is made") == q3
    assert C.derive_checks("The Hartley engagement letter.docx is saved") == [{
        "files": ["Hartley engagement letter.docx"],
        "any_of": ["Hartley engagement letter.docx", "engagement letter.docx", "letter.docx"],
    }]
    # A full path with a space in the file's name: that one file, never its last word.
    assert C.derive_checks("C:\\Clients\\Hartley\\Q3 summary.xlsx is made") == [
        {"files": ["C:\\Clients\\Hartley\\Q3 summary.xlsx"]}
    ]
    assert C.derive_checks("/home/ann/Q3 summary.xlsx is made") == [{"files": ["/home/ann/Q3 summary.xlsx"]}]
    assert C.derive_checks("C:\\Client files\\Hartley\\Q3 summary.xlsx is made") == [
        {"files": ["C:\\Client files\\Hartley\\Q3 summary.xlsx"]}
    ]
    # Nothing before a drive belongs to a full path.
    assert C.derive_checks("a copy goes to C:\\Clients\\Hartley\\Q3.xlsx") == [
        {"files": ["C:\\Clients\\Hartley\\Q3.xlsx"]}
    ]
    # A folder piece is in every name.
    assert C.derive_checks("reports/Q3 summary.xlsx is made") == [{"files": ["reports/Q3 summary.xlsx"]}]
    # A product name with a dot is not a file a try must make; in quotes it is.
    assert C.derive_checks("the migration is finished and the Node.js tests pass") == []
    assert C.derive_checks("the Next.js app builds") == []
    assert C.derive_checks("the node.js tests pass") == []
    assert C.derive_checks('"App.js" is made') == [{"files": ["App.js"]}]
    assert C.derive_checks("index.js is made") == [{"files": ["index.js"]}]
    # Review 6: only the KNOWN product names; a capital is no product. A
    # component or a build file the owner names is a file check ...
    assert C.derive_checks("App.js is made") == [{"files": ["App.js"]}]
    assert C.derive_checks("Header.js and Footer.js are made") == [{"files": ["Header.js"]}, {"files": ["Footer.js"]}]
    assert C.derive_checks("Gruntfile.js is updated") == [{"files": ["Gruntfile.js"]}]
    assert C.derive_checks("Webpack.config.js is made") == [{"files": ["Webpack.config.js"]}]
    # ... and so are the listed words that are common file names (a page's
    # chart.js, an Express app's express.js): a check, named on the card.
    assert C.derive_checks("chart.js is made") == [{"files": ["chart.js"]}]
    assert C.derive_checks("express.js is made") == [{"files": ["express.js"]}]
    # A product not on the list is a check that cannot pass: the safe side,
    # and the card says it before the yes.
    assert C.derive_checks("the Alpine.js menu opens") == [{"files": ["Alpine.js"]}]
    assert C.checks_words(C.derive_checks("the Alpine.js menu opens")) == "the file Alpine.js is made"
    # Review 6, note 4: two names that share their last words each need their
    # own file; a shorter name another check also gives never counts for both.
    assert C.derive_checks("Hartley letter.docx and Smith letter.docx are saved") == [
        {"files": ["Hartley letter.docx"]}, {"files": ["Smith letter.docx"]}
    ]
    assert C.derive_checks("report.md and Q3 report.md are made") == [
        {"files": ["report.md"]}, {"files": ["Q3 report.md"]}
    ]
    assert C.derive_checks("The Hartley engagement letter.docx and the Smith engagement Letter.docx are saved") == [
        {"files": ["Hartley engagement letter.docx"]}, {"files": ["Smith engagement Letter.docx"]}
    ]
    # One name said twice is one check, its names kept.
    assert C.derive_checks("Q3 summary.xlsx is made and Q3 summary.xlsx has totals") == q3
    # Quotes name it exactly: one name, nothing before it.
    assert C.derive_checks('the file "Q3 summary.xlsx" is made') == [{"files": ["Q3 summary.xlsx"]}]
    assert C.checks_words(q3) == "the file Q3 summary.xlsx (or summary.xlsx) is made"
    assert C.checks_words(C.derive_checks("The Hartley engagement letter.docx is saved")) == (
        "the file Hartley engagement letter.docx (or the same name without its first words, "
        "down to letter.docx) is made"
    )


@pytest.mark.parametrize(
    ("done_when", "made"),
    [
        ("Q3 summary.xlsx is made", "Q3 summary.xlsx"),
        # The words before the name may not be part of it: the name alone counts.
        ("the Q3 report.md is made", "report.md"),
    ],
)
async def test_an_unquoted_file_name_with_a_space_finishes_the_goal(
    engine, platform, orchestrator, monkeypatch, tmp_path, done_when, made
):
    """Review 5: the natural input, no quotes. The try makes the file; the
    check passes, the second model is still asked, and the goal ends itself
    (before: it looked for summary.xlsx alone and tried on until its budget
    paused it, with Mark done refused)."""
    _agent(platform)
    _hartley_project(platform, tmp_path)
    goal = await _chat_goal(engine, platform, done_when=done_when, agent_name="remy", project_id="project_hartley")
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, "Made it.", made))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert "expected file" not in str(result.get("unmet") or ""), result
    assert result["satisfied"] is True, result
    assert len(seen) == 1, "the second model still has to fail to prove it not done"
    assert engine.store.get(goal.id).state == "satisfied"


async def test_an_unquoted_full_path_with_a_space_finishes_the_goal(
    engine, platform, orchestrator, monkeypatch, tmp_path
):
    """Review 5: "C:\\Clients\\Hartley\\Q3 summary.xlsx is made", no quotes. The
    check is that full path (not "summary.xlsx"); the try makes the file in
    that folder and the goal ends itself."""
    _agent(platform)
    folder = _hartley_project(platform, tmp_path)
    target = folder / "Q3 summary.xlsx"
    goal = await _chat_goal(
        engine, platform, done_when=f"{target} is made", agent_name="remy", project_id="project_hartley"
    )
    assert goal.decoded_verifier()["checks"] == [{"files": [str(target)]}]
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, "Made it.", "Q3 summary.xlsx"))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["satisfied"] is True, result
    assert len(seen) == 1 and engine.store.get(goal.id).state == "satisfied"


@pytest.mark.parametrize(
    ("made", "satisfied"),
    [
        (("letter.docx",), False),  # one file for two names: neither named file
        (("Hartley letter.docx",), False),
        (("Hartley letter.docx", "Smith letter.docx"), True),
    ],
)
async def test_two_names_that_share_their_last_word_each_need_their_own_file(
    engine, platform, orchestrator, monkeypatch, tmp_path, made, satisfied
):
    """Review 6 (note 4): "Hartley letter.docx and Smith letter.docx are
    saved". ONE made letter.docx once passed both checks, so the goal could
    end done on the second model's word with neither letter in the ledger.
    Each letter is now its own check: only both made finishes it."""
    _agent(platform)
    _hartley_project(platform, tmp_path)
    goal = await _chat_goal(
        engine, platform, done_when="Hartley letter.docx and Smith letter.docx are saved",
        agent_name="remy", project_id="project_hartley",
    )
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, "Saved the letters.", *made))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["ok"] is True and result["satisfied"] is satisfied, result
    if satisfied:
        assert len(seen) == 1 and engine.store.get(goal.id).state == "satisfied"
    else:
        assert str(result.get("unmet") or "").startswith("expected file '"), result
        assert seen == [], "a failed check never asks the second model"
        assert engine.store.get(goal.id).state == "active"


_Q3_AND_WORDS = 'Q3 summary.xlsx is made and it says "all quotes in"'


@pytest.mark.parametrize(
    "checks",
    [
        # As derived from the owner's words: a check with several names, then the words.
        None,
        # The same expectations stored as ONE check (a goal made through POST /goals).
        [{"files": ["Q3 summary.xlsx"], "any_of": ["Q3 summary.xlsx", "summary.xlsx"],
          "summary_contains": ["all quotes in"]}],
    ],
    ids=["derived", "one-check"],
)
@pytest.mark.parametrize(("summary", "satisfied"), [("Made the Q3 summary.", False), ("Made it: all quotes in.", True)])
async def test_the_checks_after_a_file_that_counts_still_run(
    engine, platform, orchestrator, monkeypatch, tmp_path, checks, summary, satisfied
):
    """Review 6 (note 2): 'Q3 summary.xlsx is made and it says "all quotes
    in"'. The try makes Q3 summary.xlsx, so the file check passes on one of
    its names; the words are still checked, and a report without them is NOT
    done (the second model is not asked)."""
    _agent(platform)
    _hartley_project(platform, tmp_path)
    if checks is None:
        goal = await _chat_goal(
            engine, platform, done_when=_Q3_AND_WORDS, agent_name="remy", project_id="project_hartley"
        )
        assert C.names_any(goal.decoded_verifier()["checks"][0]) == ["Q3 summary.xlsx", "summary.xlsx"]
    else:
        goal = await engine.create_goal(
            name="quotes", contract_text="Get every supplier quote in.", budget={"max_dollars": 5},
            verifier={"kind": "adversarial", "checks": checks}, done_when=_Q3_AND_WORDS, origin="chat",
            agent_name="remy", project_id="project_hartley",
        )
    monkeypatch.setattr(orchestrator, "run_session", _making_run(orchestrator, summary, "Q3 summary.xlsx"))
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["ok"] is True and result["satisfied"] is satisfied, result
    if satisfied:
        assert len(seen) == 1 and engine.store.get(goal.id).state == "satisfied"
    else:
        assert result["unmet"] == "step summary does not contain 'all quotes in'", result
        assert seen == [] and engine.store.get(goal.id).state == "active"


async def test_a_try_that_made_a_different_file_does_not_finish_the_goal(
    engine, platform, orchestrator, monkeypatch, tmp_path
):
    """Review 5, the other direction: "Q3 summary.xlsx is made", and the try
    made Q2 summary.xlsx and Draft Q3 summary.xlsx (names that merely end the
    same way). Neither counts: the check fails, saying which names it looked
    for, and the second model is not asked."""
    _agent(platform)
    _hartley_project(platform, tmp_path)
    goal = await _chat_goal(
        engine, platform, done_when="Q3 summary.xlsx is made", agent_name="remy", project_id="project_hartley"
    )
    monkeypatch.setattr(
        orchestrator, "run_session",
        _making_run(orchestrator, "Made the summaries.", "Q2 summary.xlsx", "Draft Q3 summary.xlsx"),
    )
    seen: list = []
    _judge(platform, monkeypatch, "SATISFIED", seen=seen)

    result = await engine.run_iteration(goal.id)

    assert result["ok"] is True and result["satisfied"] is False, result
    unmet = str(result.get("unmet") or "")
    assert unmet.startswith("expected file 'Q3 summary.xlsx' was not found"), unmet
    assert "(nor 'summary.xlsx')" in unmet, unmet
    assert seen == [], "a failed check never asks the second model"
    assert engine.store.get(goal.id).state == "active"
