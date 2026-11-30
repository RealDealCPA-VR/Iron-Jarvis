"""The skill tryouts plan, release A: A NEW SKILL DRAFT IS TRIED THREE TIMES
ON A COPY OF THE WORK BEFORE THE OWNER SEES IT.

Through the real app factory, the real night review (``review_pass``), the
real budget, the real skill learner, the real orchestrator and agent runtime,
the real tool registry with its rehearsal gate, and the real Improvements
route. Only the model is scripted (a router that records every call). Time
is the night review's own injected moment (no sleep). Pinned, each with the
way it would fail:

* DONE WHEN: the same task on three days leaves a draft whose card says
  "Tried 3 times on a copy of your files. It did the job the way you did, 3
  of 3." — counted from three real agent runs in three practice copies, each
  judged once on the reference's own model;
* an attempt's write lands ONLY inside its own practice copy: a write to the
  original folder is held, the original files never change, and every copy is
  gone afterwards; no Undo row is written for a copy;
* a code check that fails (the attempt made no file of the kind the original
  made) is a miss whatever the judge would say, and the card says so;
* the judge's "no" is a miss with its reason; an answer the judge did not
  give is never counted as a match;
* D4: with "Approve learned skills automatically" on, a draft from repeated
  RUNS is kept only once it did the job every time, and a kept draft is not
  one of the night's suggestions; a chat's draft always waits;
* a draft that cannot be tried (its task ran commands) gets no line and
  follows the setting as before;
* DO-NOTHING CHECK: with the night review not answered, nothing is tried.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, ToolInvocation, UndoJournal
from iron_jarvis.daemon.app import create_app
from iron_jarvis.improve import budget as B
from iron_jarvis.improve import night_review as NR
from iron_jarvis.iron_proxy.pin import current as current_pin
from iron_jarvis.providers import background_call, egress
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.skills import tryout as T
from iron_jarvis.skills.learning_models import SkillProposalRecord
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import PermissionEngine
from tests.test_intel_10_checked_drafts import IN_WINDOW, seed_run
from tests.test_next_leaps_19a_repeats import ALIKE, WORDS, _monday, seed_chat

pytestmark = pytest.mark.usefixtures("no_network")

DRAFT = (
    "---\nname: bank-export-summary\ndescription: Turn a bank export into a summary.\n---\n\n"
    "# Bank export to summary\n\n1. Read the export with read file.\n"
    "2. Total each category.\n3. Write summary.md with write file.\n"
)
INPUT = "category,amount\nrent,1000\nfood,250\n"
MATCH = '{"matched": true, "missed": ""}'


class Router:
    """The model. A draft for the distill call, a JSON verdict for the judge,
    and for an agent step (it offers tools) the script ``moves(session, n)``."""

    def __init__(self) -> None:
        self.verdict = MATCH
        self.calls: list[dict] = []
        self.steps: dict[str, int] = {}
        self.write_to = "summary.md"
        #: The first step's tool call: ``write_file`` (default) or another.
        self.first: "tuple[str, dict] | None" = None

    def moves(self, sid: str, n: int) -> LLMResponse:
        if n == 0 and self.first is not None:
            return LLMResponse(tool_calls=[ToolCall(id=f"f{sid}", name=self.first[0], arguments=self.first[1])],
                               finish_reason="tool_use")
        if n == 0:
            return LLMResponse(tool_calls=[ToolCall(id=f"w{sid}", name="write_file", arguments={
                "path": self.write_to, "content": "# Summary\n\nrent 1000\nfood 250\n"})], finish_reason="tool_use")
        return LLMResponse(text="Done: summary.md has the totals per category.", finish_reason="stop")

    async def complete(self, *, system, messages, tools, provider=None, model=None, pin=False, session_id=None, **kw):
        kind = "judge" if system == T.JUDGE_SYSTEM else ("step" if tools else "draft")
        self.calls.append({
            "kind": kind, "provider": provider, "model": model, "pin": pin, "session": session_id,
            "prompt": messages[0].content if messages else "", "local_only": egress.current_scope().on,
            "background": background_call.what(), "account": getattr(current_pin(), "profile_id", None),
        })
        if kind == "step":
            n = self.steps.get(str(session_id), 0)
            self.steps[str(session_id)] = n + 1
            return SimpleNamespace(response=self.moves(str(session_id), n), provider=provider, model=model)
        text = self.verdict if kind == "judge" else DRAFT
        return SimpleNamespace(response=SimpleNamespace(text=text, tool_calls=[]), provider=provider, model=model)


@pytest.fixture
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.night_review = True  # the owner's one Yes (D-17.1)
    # Three tries in one night need more than the default 6 requests (every
    # model step counts); the default is pinned on its own below.
    p.config.night_review_requests = 20
    router = Router()
    p.router = router
    B.reset()
    NR.reset()
    work = tmp_path / "work"
    work.mkdir()
    (work / "bank-export.csv").write_text(INPUT, encoding="utf-8")
    (work / "summary.md").write_text("# Summary\n\nrent 1000\nfood 250\n", encoding="utf-8")
    s = SimpleNamespace(app=app, d=app.state.d, platform=p, router=router, client=TestClient(app),
                        engine=p.engine, work=work, home=Path(p.config.home))
    yield s
    B.reset()
    NR.reset()


def _chats(desk) -> None:
    files = (str(desk.work / "bank-export.csv"), str(desk.work / "summary.md"))
    for w in range(3):
        seed_chat(desk.engine, _monday(w), words=ALIKE if w == 1 else WORDS, tools=("read_file", "write_file"),
                  files=files, setup={"workspace_dir": str(desk.work)})


def _runs(desk, tools=("read_file", "read_file", "write_file")) -> None:
    """Three runs of the task on three Mondays (the run bar: three calls of
    two tools)."""
    for w in range(3):
        seed_run(desk.engine, _monday(w), task=WORDS if w != 1 else ALIKE, tools=tools,
                 summary="Done: summary.md has the totals.",
                 args=json.dumps({"path": str(desk.work / "bank-export.csv")}))
    # The write row of each run names the output (seed_run gives every row
    # the same args; the second row is the write).
    with session_scope(desk.engine) as db:
        for row in db.exec(select(ToolInvocation).where(ToolInvocation.tool == "write_file")):
            row.args_json = json.dumps({"path": str(desk.work / "summary.md")})
            db.add(row)
        db.commit()


def _pass(desk):
    return asyncio.run(NR.review_pass(desk.d, now=IN_WINDOW))


def _proposal(desk) -> SkillProposalRecord:
    with session_scope(desk.engine) as db:
        (prop,) = list(db.exec(select(SkillProposalRecord)))
        db.expunge(prop)
        return prop


def _tryout_sessions(desk) -> list[Session]:
    with session_scope(desk.engine) as db:
        rows = [s for s in db.exec(select(Session)) if str(s.origin or "").startswith(T.ORIGIN)]
        for r in rows:
            db.expunge(r)
        return rows


def _skill_lines(desk) -> list[str]:
    res = desk.client.get("/improvements")
    assert res.status_code == 200
    (item,) = [i for i in res.json()["items"] if i["kind"] == "skill"]
    return item["evidence"]


# --------------------------------------------------------------------------- #
# DONE WHEN: tried three times, judged, said on the card
# --------------------------------------------------------------------------- #
def test_the_draft_is_tried_three_times_on_a_copy_and_the_card_says_3_of_3(desk):
    _chats(desk)
    before = {p.name: p.read_bytes() for p in desk.work.iterdir()}
    got = _pass(desk)
    assert got["state"] == "done"
    prop = _proposal(desk)
    assert prop.status == "pending"
    tryout = T.load(prop.tryout_json)
    assert tryout["state"] == T.TRIED and T.counts(tryout) == (3, 3)
    assert "Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3." in _skill_lines(desk)
    # Three real agent runs, each in its own practice copy, each rehearsed,
    # on the reference's own model, the draft in its prompt.
    sessions = _tryout_sessions(desk)
    assert len(sessions) == 3
    for n, sess in enumerate(sorted(sessions, key=lambda s: s.created_at), start=1):
        opts = json.loads(sess.options_json)
        assert opts["rehearsal_id"] == T.rehearsal_id(prop.id, n)
        assert opts["tryout_skill"] == prop.body_md and opts["skip_memory"] is True
        assert (sess.provider, sess.model) == ("claude-cli", "claude-sonnet-4-6")
        assert Path(sess.workspace_path).resolve() == T.attempt_folder(desk.home, prop.id, n).resolve()
    steps = [c for c in desk.router.calls if c["kind"] == "step"]
    assert steps and all(c["provider"] == "claude-cli" for c in steps)
    # Its write RAN, inside the copy: a real ledger row, not a rehearsed one.
    with session_scope(desk.engine) as db:
        writes = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.tool == "write_file"))
                  if r.session_id in {s.id for s in sessions}]
        undo = [u for u in db.exec(select(UndoJournal))]
    assert len(writes) == 3 and all(r.ok and not r.rehearsed for r in writes)
    assert undo == [], "a practice copy's write left an Undo"
    # Judged once per attempt, on the reference's own model, in the night
    # review's background lane, the work fenced as data.
    judges = [c for c in desk.router.calls if c["kind"] == "judge"]
    assert len(judges) == 3
    assert all((c["provider"], c["model"], c["pin"]) == ("claude-cli", "claude-sonnet-4-6", True) for c in judges)
    assert all(c["background"] == "night_review" for c in judges)
    assert "rent 1000" in judges[0]["prompt"] and "Final reply" in judges[0]["prompt"]
    # The original folder is as it was; every copy is gone.
    assert {p.name: p.read_bytes() for p in desk.work.iterdir()} == before
    assert not (desk.home / T.FOLDER / prop.id).exists()


def test_a_write_outside_the_copy_is_held_and_the_attempt_is_a_miss(desk):
    _chats(desk)
    desk.router.write_to = str(desk.work / "summary.md")  # the ORIGINAL folder
    before = {p.name: p.read_bytes() for p in desk.work.iterdir()}
    _pass(desk)
    prop = _proposal(desk)
    assert T.counts(T.load(prop.tryout_json)) == (0, 3)
    assert {p.name: p.read_bytes() for p in desk.work.iterdir()} == before
    with session_scope(desk.engine) as db:
        ids = {s.id for s in _tryout_sessions(desk)}
        writes = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.tool == "write_file"))
                  if r.session_id in ids]
    assert len(writes) == 3 and all(r.rehearsed for r in writes)
    # A code check failed: the judge was never asked, and the card says why.
    assert not [c for c in desk.router.calls if c["kind"] == "judge"]
    assert ("Tried 3 times on a copy of your files. It did not do the job the way you did any time. "
            "Where it fell short: it did not make a .md file.") in _skill_lines(desk)


def test_the_judge_s_no_is_a_miss_with_its_reason(desk):
    _chats(desk)
    desk.router.verdict = '{"matched": false, "missed": "The totals per category are missing."}'
    _pass(desk)
    assert ("Tried 3 times on a copy of your files. It did not do the job the way you did any time. "
            "Where it fell short: the totals per category are missing.") in _skill_lines(desk)


def test_an_answer_the_judge_did_not_give_is_never_a_match(desk):
    _chats(desk)
    desk.router.verdict = "Looks good to me!"
    _pass(desk)
    tryout = T.load(_proposal(desk).tryout_json)
    assert T.counts(tryout) == (0, 3)
    assert not T.passed_every_time(tryout)


# --------------------------------------------------------------------------- #
# D4: kept unasked only at 3 of 3, and then not a suggestion
# --------------------------------------------------------------------------- #
def test_a_run_draft_is_kept_by_the_setting_only_after_it_did_the_job_every_time(desk):
    desk.platform.config.skill_learning_auto_approve = True
    _runs(desk)
    got = _pass(desk)
    prop = _proposal(desk)
    assert T.counts(T.load(prop.tryout_json)) == (3, 3)
    assert prop.status == "approved"
    assert got["made"] == 0, "a draft kept by the setting was counted as a suggestion"


def test_a_run_draft_that_missed_waits_even_with_the_setting_on(desk):
    desk.platform.config.skill_learning_auto_approve = True
    _runs(desk)
    desk.router.verdict = '{"matched": false, "missed": "no totals"}'
    got = _pass(desk)
    assert _proposal(desk).status == "pending" and got["made"] == 1


def test_a_chat_draft_always_waits(desk):
    desk.platform.config.skill_learning_auto_approve = True
    _chats(desk)
    _pass(desk)
    assert _proposal(desk).status == "pending"


def test_a_draft_whose_task_ran_commands_is_not_tried_has_no_line_and_follows_the_setting(desk):
    desk.platform.config.skill_learning_auto_approve = True
    _runs(desk, tools=("read_file", "run_code", "write_file"))  # it ran commands
    _pass(desk)
    prop = _proposal(desk)
    assert T.load(prop.tryout_json) == {"state": T.NOT_TRIED, "why": "commands", "at": T.load(prop.tryout_json)["at"]}
    assert prop.status == "approved"
    assert not _tryout_sessions(desk)
    assert not [c for c in desk.router.calls if c["kind"] in ("step", "judge")]


def test_do_nothing_check_with_the_night_review_not_answered_nothing_is_tried(desk):
    desk.platform.config.night_review = None
    _chats(desk)
    assert _pass(desk) is None
    assert not _tryout_sessions(desk)


# --------------------------------------------------------------------------- #
# the gate, through the real registry
# --------------------------------------------------------------------------- #
def _ctx(p, workspace: Path, rehearsal: str) -> ToolContext:
    return ToolContext(workspace=workspace, session_id="s-try", agent_run_id="r-try", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, rehearsal_id=rehearsal)


@pytest.mark.parametrize("perm", ["allow", "ask"])
async def test_a_write_inside_the_attempt_s_own_copy_runs(tmp_path, perm):
    from iron_jarvis.platform import build_platform

    p = build_platform(str(tmp_path / "home"))
    folder = T.attempt_folder(p.config.home, "skp_x", 1)
    folder.mkdir(parents=True)
    perms = PermissionEngine({**p.config.permissions, "write_file": perm})
    res = await p.registry.invoke("write_file", {"path": "out.md", "content": "hi"},
                                  _ctx(p, folder, T.rehearsal_id("skp_x", 1)), perms)
    assert res.ok, res.error
    assert (folder / "out.md").read_text(encoding="utf-8") == "hi"


@pytest.mark.parametrize("how", ["outside", "other_rehearsal", "other_attempt", "denied"])
async def test_every_other_write_in_a_tryout_is_held_or_refused(tmp_path, how):
    from iron_jarvis.platform import build_platform

    p = build_platform(str(tmp_path / "home"))
    folder = T.attempt_folder(p.config.home, "skp_x", 1)
    folder.mkdir(parents=True)
    rid = T.rehearsal_id("skp_x", 1)
    path = "out.md"
    perm = "allow"
    workspace = folder
    if how == "outside":
        path = str(tmp_path / "out.md")
    elif how == "other_rehearsal":
        rid = "reh_06a_test"
    elif how == "other_attempt":
        workspace = T.attempt_folder(p.config.home, "skp_x", 2)
        workspace.mkdir(parents=True)
    else:
        perm = "deny"
    perms = PermissionEngine({**p.config.permissions, "write_file": perm})
    await p.registry.invoke("write_file", {"path": path, "content": "hi"}, _ctx(p, workspace, rid), perms)
    assert not (folder / "out.md").exists() and not (tmp_path / "out.md").exists()
    assert not (workspace / "out.md").exists()


async def test_a_send_in_a_tryout_is_held(tmp_path):
    from iron_jarvis.platform import build_platform

    p = build_platform(str(tmp_path / "home"))
    folder = T.attempt_folder(p.config.home, "skp_x", 1)
    folder.mkdir(parents=True)
    perms = PermissionEngine({**p.config.permissions, "notify": "allow"})
    res = await p.registry.invoke("notify", {"message": "the summary is ready"},
                                  _ctx(p, folder, T.rehearsal_id("skp_x", 1)), perms)
    assert res.ok and res.output.startswith("Rehearsal: not done.")


# --------------------------------------------------------------------------- #
# the line, by code from the counts
# --------------------------------------------------------------------------- #
def _t(*rows, state=T.TRIED):
    return {"state": state, "attempts": [dict(r, judged=r.get("judged", True)) for r in rows]}


def test_the_line_is_built_from_the_counts():
    hit, miss = {"matched": True}, {"matched": False, "missed": "it did not finish."}
    assert T.line(_t(hit, hit, hit)) == "Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3."
    assert T.line(_t(hit, miss, hit)) == ("Tried 3 times on a copy of your files. It did the job the way you did, "
                                          "2 of 3. Where it fell short: it did not finish.")
    # An attempt the judge never answered is counted neither way.
    assert T.line(_t(hit, hit, {"matched": False, "judged": False})) == (
        "Tried 2 times on a copy of your files. It did the job the way you did, 2 of 2.")
    assert T.line(_t(hit, state=T.TRYING)) == ""
    assert T.line({"state": T.NOT_TRIED, "why": "commands"}) == ""
    assert T.line("") == ""
    assert not T.passed_every_time(_t(hit, hit))
    assert T.passed_every_time(_t(hit, hit, hit))


@pytest.mark.parametrize("how", ["outside", "other_attempt_s_folder"])
def test_each_check_of_the_gate_refuses_on_its_own(tmp_path, monkeypatch, how):
    """The tool's own ``safe_path`` refuses these too; with it answering
    anything (a tool that writes where it is told), the gate's OWN checks
    still refuse: the path must be inside the folder, and the run's
    workspace must be this attempt's own copy."""
    from iron_jarvis.tools import base as TB
    from iron_jarvis.tools.builtins import WriteFileTool

    monkeypatch.setattr(TB, "safe_path", lambda ws, raw: Path(raw) if Path(raw).is_absolute() else Path(ws) / raw)
    home = tmp_path / "home"
    own, other = T.attempt_folder(home, "skp_x", 1), T.attempt_folder(home, "skp_x", 2)
    own.mkdir(parents=True)
    other.mkdir(parents=True)
    ctx = SimpleNamespace(rehearsal_id=T.rehearsal_id("skp_x", 1), config=SimpleNamespace(home=home),
                          workspace=own)
    tool = WriteFileTool()
    assert T.writes_inside_practice(tool, {"path": "out.md"}, ctx)
    if how == "outside":
        args = {"path": str(tmp_path / "out.md")}
    else:
        ctx.workspace = other
        args = {"path": str(own / "out.md")}
    assert not T.writes_inside_practice(tool, args, ctx)


# --------------------------------------------------------------------------- #
# the review's fixes
# --------------------------------------------------------------------------- #
def test_every_model_step_counts_and_the_night_s_limit_is_never_passed(desk):
    """At the default limit (6) three tries do not fit one night: every step
    of a try's run and its judging count. The limit is never passed, a try
    the limit cut short is counted neither way, and the next nights carry on
    until all three are judged."""
    from datetime import timedelta

    desk.platform.config.night_review_requests = B.DEFAULT_CAP
    _chats(desk)
    home = desk.platform.config.home
    for night in range(6):
        at = IN_WINDOW + timedelta(days=night)
        asyncio.run(NR.review_pass(desk.d, now=at))
        assert B.requests_tonight(home, NR.night_of(desk.platform.config, at)) <= B.DEFAULT_CAP
        tryout = T.load(_proposal(desk).tryout_json)
        if tryout.get("state") == T.TRIED:
            break
    assert night >= 1, "three tries fit one night at the default limit"
    assert T.counts(tryout) == (3, 3)
    assert all(a.get("judged") for a in tryout["attempts"])


def test_a_write_the_copy_cannot_let_through_is_never_blamed_on_the_skill(desk):
    """``rename_file`` works its target out its own way, so the gate holds it
    even inside the copy. The copy cannot show whether the skill works: the
    try counts neither way, and the card says nothing."""
    _chats(desk)
    desk.router.first = ("rename_file", {"path": "bank-export.csv", "new_path": "summary.md"})
    _pass(desk)
    tryout = T.load(_proposal(desk).tryout_json)
    assert tryout["state"] == T.TRIED and T.counts(tryout) == (0, 0)
    assert all(a.get("held") for a in tryout["attempts"])
    assert not any(line.startswith("Tried") for line in _skill_lines(desk))


def test_a_draft_the_budget_refuses_never_holds_up_a_newer_one(desk):
    """The oldest draft's work ran on a model that bills per use: refused
    (nothing spent). The newer draft is still tried tonight."""
    _chats(desk)
    _pass(desk)  # the first draft, tried
    older = _proposal(desk)
    with session_scope(desk.engine) as db:
        row = db.get(SkillProposalRecord, older.id)
        ev = json.loads(row.evidence_json)
        for u in ev["units"]:
            u["provider"], u["model"] = "openai", "gpt-5"
        row.evidence_json = json.dumps(ev)
        row.tryout_json = ""
        db.add(row)
        newer = SkillProposalRecord(kind="create", skill_name="newer", body_md=DRAFT, source="chat",
                                    evidence_json=older.evidence_json.replace("openai", "x"))
        db.add(newer)
        db.commit()
        newer_id = newer.id
    picked, _stale = NR._tryout_drafts(desk.platform)
    assert [p.id for p in picked][:2] == [older.id, newer_id]
    from datetime import timedelta

    asyncio.run(NR.review_pass(desk.d, now=IN_WINDOW + timedelta(days=1)))
    with session_scope(desk.engine) as db:
        assert T.load(db.get(SkillProposalRecord, older.id).tryout_json) == {}
        assert T.load(db.get(SkillProposalRecord, newer_id).tryout_json)["state"] == T.TRIED


def test_a_draft_that_waited_too_long_is_not_tried_and_follows_the_setting(desk):
    """A draft whose tryout never got a night (here the limit of 1 request
    went to writing it) is not tried once it is FRESH_DAYS old: it follows
    "Approve learned skills automatically" as before."""
    from datetime import timedelta

    desk.platform.config.skill_learning_auto_approve = True
    desk.platform.config.night_review_requests = 1
    _runs(desk)
    _pass(desk)
    prop = _proposal(desk)
    assert prop.status == "pending" and T.load(prop.tryout_json) == {}  # it waits for its tryout (D4)
    with session_scope(desk.engine) as db:
        row = db.get(SkillProposalRecord, prop.id)
        row.created_at = row.created_at - timedelta(days=T.FRESH_DAYS + 1)
        db.add(row)
        db.commit()
    desk.platform.config.night_review_requests = 20
    asyncio.run(NR.review_pass(desk.d, now=IN_WINDOW + timedelta(days=1)))
    prop = _proposal(desk)
    assert T.load(prop.tryout_json)["why"] == "waited" and prop.status == "approved"
    assert not _tryout_sessions(desk)


def test_a_restart_during_a_try_offers_no_continue(desk):
    """The restart's reconcile closes a try's run as failed but never tags it
    interrupted: no Continue on the bell, the Overview or the status line."""
    from iron_jarvis.core.models import SessionStatus

    with session_scope(desk.engine) as db:
        db.add(Session(task="t", status=SessionStatus.ACTIVE, origin=f"{T.ORIGIN}skp_x", provider="mock"))
        db.add(Session(task="u", status=SessionStatus.ACTIVE, provider="mock"))
        db.commit()
    desk.platform.orchestrator.reconcile_interrupted_sessions()
    got = desk.client.get("/sessions/interrupted").json()
    tasks = [r["task"] for r in got.get("sessions", got if isinstance(got, list) else [])]
    assert "u" in tasks and "t" not in tasks
