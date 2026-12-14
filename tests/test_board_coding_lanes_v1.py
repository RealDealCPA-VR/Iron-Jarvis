"""24-a (R3.6): the board's Coding view puts each piece of coding work in ONE
lane, worked out from Iron Jarvis's own records (``harness/board``).

Real records in a scratch database (Chat › Code sessions, their transcripts
and git facts, Build › Code rows, Tonight's list, the folder's coding record,
the pull-request watch); the turn registry's states and Build › Code's live
state are stand-ins. Never the running app, a model or a coding tool.

Pinned (the plan's table):
* a paused ask is Needs you;
* a passed check with changes not merged is Ready to review;
* a merged branch is Merged, a merge an Undo reversed is not, and a merge
  older than two weeks has left the board;
* a started night task is ONE card (its session's), a queued one its own;
* a session that changed nothing and is not working is absent;
* failing tests, an open "Resume when ready" limit card and a failed night
  task are Needs you; a Build › Code reply whose check failed is Needs you;
* attempts nest under their session through ``parents``;
* the done-when: two working sessions, one waiting on an answer and three
  passed branches give 2, 1 and 3 in the right lanes.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlmodel import create_engine

from iron_jarvis.core.db import init_db, session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.harness import board as BD
from iron_jarvis.harness import night as N
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness import sessions as HS

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{(tmp_path / 'ij.db').as_posix()}")
    init_db(eng)
    BD.forget_cache()
    return eng


@pytest.fixture()
def folder(tmp_path):
    f = tmp_path / "shop"
    f.mkdir()
    return str(f)


def session(engine, folder: str, title: str, *, git: "dict | None" = None, lines: "list | None" = None,
            setup: "dict | None" = None) -> str:
    raw = dict(setup or {})
    if git is not None:
        raw["git"] = {"repo": folder, "checkout": folder, "worktree": folder + ".ij-worktrees/x",
                      "branch": "ij/" + title.lower().replace(" ", "-"), "base": "main", **git}
    row = HS.create(engine, folder, title, raw)
    if lines is not None:
        with session_scope(engine) as db:
            r = db.get(ChatThreadRecord, row.id)
            r.messages_json = json.dumps(lines)
            db.add(r)
            db.commit()
    return row.id


def changed(engine, sid: str, folder: str, *, turn: str = "t1", checked: str = "", verdict: str = "",
            how: str = "", surface: str = SB.SURFACE_CODE, tool: str = SB.TOOL_JARVIS) -> None:
    assert SB.note(engine, session_id=sid, ref=f"{sid}:{turn}", folder=folder, surface=surface, tool=tool,
                   checked=checked, verdict=verdict, how=how)


def passed_line(turn: str = "t1") -> dict:
    return {"role": "assistant", "turnId": turn, "content": "done", "finish": {"tests": "passed"}}


def failed_line(turn: str = "t1") -> dict:
    return {"role": "assistant", "turnId": turn, "content": "done", "finish": {"tests": "failed"}}


def board(engine, **kw):
    return BD.cards(engine, None, now=NOW, **kw)


def lane_by_id(view) -> dict:
    return {c["id"]: c["lane"] for c in view["cards"]}


# --------------------------------------------------------------------------- #
# the pure rule
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("facts,lane", [
    ({"asking": True, "running": True}, BD.NEEDS_YOU),
    ({"running": True, "unsettled": True, "check": "failed"}, BD.WORKING),
    ({"checking": True}, BD.WORKING),
    ({"fixing": True}, BD.WORKING),
    ({"queued": True}, BD.QUEUED),
    ({"limit": True}, BD.NEEDS_YOU),
    ({"night_needs": "It failed."}, BD.NEEDS_YOU),
    ({"unsettled": True, "check": "passed"}, BD.READY),
    ({"unsettled": True, "check": ""}, BD.READY),
    ({"unsettled": True, "check": "failed"}, BD.NEEDS_YOU),
    ({"unsettled": True, "check": "passed", "not_done": "2 points of the request still need work."}, BD.NEEDS_YOU),
    ({"pr_open": True, "pr_checks": BD.PR_PASSING}, BD.READY),
    ({"pr_open": True, "pr_checks": BD.PR_FAILING}, BD.NEEDS_YOU),
    ({"attempts": {"finished": 2, "total": 3}}, BD.READY),
    ({"attempts": {"finished": 0, "total": 3}}, BD.NEEDS_YOU),
    ({"merged_at": (NOW - timedelta(days=3)).isoformat()}, BD.MERGED),
    ({"merged_at": (NOW - timedelta(days=15)).isoformat()}, ""),
    ({}, ""),
])
def test_lane_of_reads_the_facts_in_order(facts, lane):
    assert BD.lane_of(facts, NOW) == lane


def test_every_lane_has_its_words():
    assert BD.LANE_WORDS == {"queued": "Queued", "working": "Working", "needs_you": "Needs you",
                             "ready": "Ready to review", "merged": "Merged"}
    for lane in BD.LANES:
        assert "land" not in BD.LANE_WORDS[lane].lower() and "green" not in BD.LANE_WORDS[lane].lower()


def test_a_check_count_is_never_guessed():
    assert BD.count_words(14, 14) == "14 of 14 passed"
    assert BD.count_words(None, 3) == ""
    assert BD.count_words(0, 0) == ""
    assert BD.count_words(True, 1) == ""


# --------------------------------------------------------------------------- #
# from the records
# --------------------------------------------------------------------------- #


def test_a_paused_ask_is_needs_you(engine, folder):
    sid = session(engine, folder, "Ask me", lines=[passed_line()])
    changed(engine, sid, folder, checked="passed")
    view = BD.cards(engine, None, now=NOW, states={sid: {"running": True, "waiting": True}})
    card = next(c for c in view["cards"] if c["id"] == f"code:{sid}")
    assert card["lane"] == BD.NEEDS_YOU
    assert card["why"] == BD.W_ASKING


def test_a_passed_check_with_changes_is_ready_to_review(engine, folder):
    sid = session(engine, folder, "Fix the cart", lines=[passed_line()])
    changed(engine, sid, folder, checked="passed")
    card = next(c for c in board(engine)["cards"] if c["id"] == f"code:{sid}")
    assert card["lane"] == BD.READY
    assert card["check"] == "Its tests passed."
    assert card["why"] == BD.W_PASSED
    assert card["tool"] == "jarvis" and card["folder"] == folder and card["folder_name"] == "shop"


def test_failing_tests_after_a_fix_read_as_passing(engine, folder):
    """The check's LAST verdict (``after``), the night shift's reading."""
    line = {"role": "assistant", "turnId": "t1", "content": "x", "finish": {"tests": "failed", "after": "passed"}}
    sid = session(engine, folder, "Fixed later", lines=[line])
    changed(engine, sid, folder, checked="failed")
    assert lane_by_id(board(engine))[f"code:{sid}"] == BD.READY


def test_failing_tests_are_needs_you(engine, folder):
    sid = session(engine, folder, "Broke it", lines=[failed_line()])
    changed(engine, sid, folder, checked="failed")
    card = next(c for c in board(engine)["cards"] if c["id"] == f"code:{sid}")
    assert card["lane"] == BD.NEEDS_YOU and card["why"] == BD.W_TESTS_FAILED


def test_a_merged_branch_is_merged_and_a_reversed_or_old_one_is_not(engine, folder):
    recent = (NOW - timedelta(days=2)).isoformat()
    old = (NOW - timedelta(days=20)).isoformat()
    merged = session(engine, folder, "Merged one", git={"merged_at": recent, "merged_into": "main",
                                                        "merge_commit": "abcdef123456"})
    changed(engine, merged, folder, checked="passed", verdict=SB.KEPT, how=SB.HOW_MERGED)
    gone = session(engine, folder, "Old one", git={"merged_at": old, "merged_into": "main"})
    changed(engine, gone, folder, checked="passed", verdict=SB.KEPT, how=SB.HOW_MERGED)
    undone = session(engine, folder, "Undone one", git={"merged_at": recent, "merged_into": "main",
                                                        "merge_commit": "abcdef123456",
                                                        "merge_reversed": "abcdef123456"})
    view = board(engine)
    lanes = lane_by_id(view)
    assert lanes[f"code:{merged}"] == BD.MERGED
    assert next(c for c in view["cards"] if c["id"] == f"code:{merged}")["why"] == "Merged into main."
    assert f"code:{gone}" not in lanes
    # Undo reversed it and nothing of it is undecided: it is not "Merged".
    assert lanes.get(f"code:{undone}") != BD.MERGED


def test_a_started_night_task_is_one_card_and_a_queued_one_its_own(engine, folder):
    sid = session(engine, folder, "Night work", git={}, lines=[passed_line()])
    changed(engine, sid, folder, checked="passed")
    started = N.add_task(engine, folder=folder, words="Tidy the README\nmore words")
    N.mark_running(engine, started["id"], "2026-11-27")
    N.set_session(engine, started["id"], thread_id=sid, turn_id="t1")
    waiting = N.add_task(engine, folder=folder, words="Update the changelog")
    view = board(engine)
    ids = [c["id"] for c in view["cards"]]
    assert ids.count(f"code:{sid}") == 1
    assert f"night:{started['id']}" not in ids  # never twice
    card = next(c for c in view["cards"] if c["id"] == f"code:{sid}")
    assert card["lane"] == BD.WORKING and card["night"] is True and card["why"] == BD.W_NIGHT_RUNNING
    queued = next(c for c in view["cards"] if c["id"] == f"night:{waiting['id']}")
    assert queued["lane"] == BD.QUEUED and queued["title"] == "Update the changelog"


def test_a_failed_night_task_is_needs_you_until_its_session_is_archived(engine, folder):
    sid = session(engine, folder, "Failed at night", git={})
    task = N.add_task(engine, folder=folder, words="Do it")
    N.mark_running(engine, task["id"], "2026-11-27")
    N.set_session(engine, task["id"], thread_id=sid, turn_id="t1")
    N.finish_task(engine, task["id"], N.FAILED)
    assert lane_by_id(board(engine))[f"code:{sid}"] == BD.NEEDS_YOU
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, sid)
        r.archived_at = datetime(2026, 11, 28, 11, 0)
        db.add(r)
        db.commit()
    ids = [c["id"] for c in board(engine)["cards"]]
    assert f"code:{sid}" not in ids and f"night:{task['id']}" not in ids


def _failed_night_task(engine, folder: str, sid: str, turn: str = "t1") -> dict:
    task = N.add_task(engine, folder=folder, words="Do it")
    N.mark_running(engine, task["id"], "2026-11-27")
    N.set_session(engine, task["id"], thread_id=sid, turn_id=turn)
    N.finish_task(engine, task["id"], N.FAILED)
    return task


def test_a_failed_night_task_the_user_carried_on_from_is_its_newest_work(engine, folder):
    """The night task's failure is the card's story only while its turn is
    the session's newest work: a newer reply the user asked for decides."""
    fixed = session(engine, folder, "Fixed by day", git={},
                    lines=[failed_line("t1"), {"role": "user", "turnId": "t2", "content": "fix it"},
                           passed_line("t2")])
    changed(engine, fixed, folder, turn="t1", checked="failed")
    changed(engine, fixed, folder, turn="t2", checked="passed")
    _failed_night_task(engine, folder, fixed)
    # A newer reply that changed nothing still means the user has carried on.
    asked = session(engine, folder, "Asked by day", git={},
                    lines=[passed_line("t1"), {"role": "assistant", "turnId": "t2", "content": "it is fine"}])
    changed(engine, asked, folder, turn="t1", checked="passed")
    _failed_night_task(engine, folder, asked)
    # ... and one nobody carried on from still needs you.
    left = session(engine, folder, "Left alone", git={}, lines=[passed_line("t1")])
    changed(engine, left, folder, turn="t1", checked="passed")
    _failed_night_task(engine, folder, left)
    view = board(engine)
    by_id = {c["id"]: c for c in view["cards"]}
    assert (by_id[f"code:{fixed}"]["lane"], by_id[f"code:{fixed}"]["why"]) == (BD.READY, BD.W_PASSED)
    assert (by_id[f"code:{asked}"]["lane"], by_id[f"code:{asked}"]["why"]) == (BD.READY, BD.W_PASSED)
    assert (by_id[f"code:{left}"]["lane"], by_id[f"code:{left}"]["why"]) == (BD.NEEDS_YOU, BD.W_NIGHT_FAILED)


def test_a_session_that_changed_nothing_is_absent(engine, folder):
    quiet = session(engine, folder, "Just asked", lines=[{"role": "assistant", "turnId": "t1", "content": "hi"}])
    thrown = session(engine, folder, "Thrown away", git={"removed_at": NOW.isoformat()})
    changed(engine, thrown, folder, verdict=SB.THROWN, how=SB.HOW_DISCARDED)
    lanes = lane_by_id(board(engine))
    assert f"code:{quiet}" not in lanes and f"code:{thrown}" not in lanes
    # ... but a running one is Working.
    assert lane_by_id(BD.cards(engine, None, now=NOW, states={quiet: {"running": True}}))[f"code:{quiet}"] \
        == BD.WORKING


def test_a_limit_card_is_needs_you(engine, folder):
    sid = session(engine, folder, "At the limit",
                  setup={"account_limit": {"account": "acc-1", "provider": "anthropic", "kind": "limit"}})
    lanes = lane_by_id(board(engine))
    assert lanes.get(f"code:{sid}") == BD.NEEDS_YOU


def test_a_committed_folder_session_is_merged(engine, folder):
    sid = session(engine, folder, "In the folder", lines=[passed_line()])
    changed(engine, sid, folder, checked="passed", verdict=SB.KEPT, how=SB.HOW_COMMITTED)
    card = next(c for c in board(engine)["cards"] if c["id"] == f"code:{sid}")
    assert card["lane"] == BD.MERGED and card["why"] == BD.W_COMMITTED


def test_attempts_nest_under_their_session(engine, folder):
    card = {"items": [
        {"id": "try1", "label": "Claude", "state": "done"},
        {"id": "try2", "label": "GPT", "state": "failed", "why": "error"},
    ]}
    sid = session(engine, folder, "Council", lines=[{"role": "assistant", "turnId": "t1", "content": "",
                                                     "attempts": card}])
    # The seam that keeps the record notes each attempt that changed files.
    for aid in ("try1", "try2"):
        assert SB.note(engine, session_id=sid, ref=SB.attempt_ref(sid, "t1", aid), folder=folder,
                       surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS, unit=SB.UNIT_ATTEMPT)
    view = board(engine)
    parent = f"code:{sid}"
    assert lane_by_id(view)[parent] == BD.READY
    kids = [c for c in view["cards"] if view["parents"].get(c["id"]) == parent]
    assert len(kids) == 2 and all(k["lane"] == BD.READY for k in kids)
    assert view["counts"][BD.READY] == 1  # a nested attempt is not counted as its own work


def test_a_build_code_reply_whose_check_failed_is_needs_you(engine, folder):
    from iron_jarvis.hosted import store as HSTORE
    from iron_jarvis.hosted.models import HostedSessionRecord

    HSTORE.ensure_table(engine)
    with session_scope(engine) as db:
        db.add(HostedSessionRecord(id="app_x", harness="codex", folder=folder, title="Codex fix"))
        db.add(HostedSessionRecord(id="app_y", harness="claude-code", folder=folder, title="Claude ask"))
        db.add(HostedSessionRecord(id="app_z", harness="claude-code", folder=folder, title="Quiet"))
        db.commit()
    changed(engine, "app_x", folder, checked="failed", surface=SB.SURFACE_TOOL, tool="codex")
    changed(engine, "app_y", folder, checked="passed", surface=SB.SURFACE_TOOL, tool="claude-code")
    live = {"app_y": SimpleNamespace(turn=SimpleNamespace(running=True), asks={"a1": object()})}
    view = BD.cards(engine, SimpleNamespace(live=live), now=NOW)
    lanes = lane_by_id(view)
    assert lanes["tool:app_x"] == BD.NEEDS_YOU
    assert lanes["tool:app_y"] == BD.NEEDS_YOU  # an open question
    assert "tool:app_z" not in lanes
    assert next(c for c in view["cards"] if c["id"] == "tool:app_x")["tool"] == "codex"


def test_a_build_code_limit_card_or_a_reply_that_did_not_finish_is_needs_you(engine, folder, tmp_path):
    """Build › Code's own live state: the newest reply showed its account's
    limit card, an armed wait on the account's reset, a reply that failed or
    stopped at its limit. A limit card is Needs you even with no changes."""
    from iron_jarvis.hosted import carry_on as CO
    from iron_jarvis.hosted import store as HSTORE
    from iron_jarvis.hosted.models import HostedSessionRecord

    HSTORE.ensure_table(engine)
    ids = ("app_l", "app_n", "app_f", "app_m", "app_w", "app_ok", "app_old")
    with session_scope(engine) as db:
        for sid in ids:
            db.add(HostedSessionRecord(id=sid, harness="claude-code", folder=folder, title=sid))
        db.commit()
    for sid in ("app_l", "app_f", "app_m", "app_w", "app_ok", "app_old"):
        changed(engine, sid, folder, surface=SB.SURFACE_TOOL, tool="claude-code")

    def turn(status: str, account_limit: bool = False):
        return SimpleNamespace(running=False, status=status, account_limit=account_limit)

    home = tmp_path / "home"
    CO._write(CO._path(home, "app_w", CO.LIMITS_FILE),
              {"wait": {"account": "", "resets_at": "2026-11-28T15:00:00Z", "armed_at": NOW.isoformat()}})
    live = {
        "app_l": SimpleNamespace(turn=turn("failed", True), asks={}),
        "app_n": SimpleNamespace(turn=turn("failed", True), asks={}),
        "app_f": SimpleNamespace(turn=turn("failed"), asks={}),
        "app_m": SimpleNamespace(turn=turn("max_turns"), asks={}),
        "app_w": SimpleNamespace(turn=None, asks={}),
        "app_ok": SimpleNamespace(turn=turn("done"), asks={}),
        # An old limit the newest reply moved past is not the card's story.
        "app_old": SimpleNamespace(turn=turn("done"), asks={}, limit=object()),
    }
    view = BD.cards(engine, SimpleNamespace(live=live, home=home), now=NOW)
    got = {c["id"]: (c["lane"], c["why"]) for c in view["cards"]}
    assert got["tool:app_l"] == (BD.NEEDS_YOU, BD.W_LIMIT)
    assert got["tool:app_n"] == (BD.NEEDS_YOU, BD.W_LIMIT)
    assert got["tool:app_f"] == (BD.NEEDS_YOU, BD.W_REPLY_FAILED)
    assert got["tool:app_m"] == (BD.NEEDS_YOU, BD.W_AT_LIMIT)
    assert got["tool:app_w"] == (BD.NEEDS_YOU, BD.W_LIMIT)
    assert got["tool:app_ok"] == (BD.READY, BD.W_UNCHECKED)
    assert got["tool:app_old"] == (BD.READY, BD.W_UNCHECKED)


def test_only_the_named_folder(engine, folder, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    a = session(engine, folder, "Here", lines=[passed_line()])
    changed(engine, a, folder, checked="passed")
    b = session(engine, str(other), "There", lines=[passed_line()])
    changed(engine, b, str(other), checked="passed")
    ids = [c["id"] for c in board(engine, folder=folder)["cards"]]
    assert ids == [f"code:{a}"]


def test_the_done_when_two_working_one_waiting_three_passed(engine, folder):
    states = {}
    for i in range(2):
        sid = session(engine, folder, f"Working {i}")
        states[sid] = {"running": True, "waiting": False}
    asking = session(engine, folder, "Waiting on you")
    states[asking] = {"running": True, "waiting": True}
    for i in range(3):
        sid = session(engine, folder, f"Passed {i}", git={}, lines=[passed_line()])
        changed(engine, sid, folder, checked="passed")
    view = BD.cards(engine, None, now=NOW, states=states)
    assert view["counts"] == {"queued": 0, "working": 2, "needs_you": 1, "ready": 3, "merged": 0}
    said = BD.words(view)
    assert "Working 2" in said and "Needs you 1" in said and "Ready to review 3" in said


def test_a_helper_in_another_lane_than_its_lead_is_its_own_card(engine, folder):
    """A Build › Code helper nests under its lead only when both sit in the
    same lane. A helper waiting for the user's answer under a running lead
    is its own Needs you card: counted, and named in chat's words."""
    from iron_jarvis.hosted import store as HSTORE
    from iron_jarvis.hosted.models import HostedSessionRecord

    HSTORE.ensure_table(engine)
    with session_scope(engine) as db:
        db.add(HostedSessionRecord(id="app_lead", harness="claude-code", folder=folder, title="Lead"))
        db.add(HostedSessionRecord(id="app_help", harness="claude-code", folder=folder, title="Helper",
                                   handed_from="app_lead"))
        db.add(HostedSessionRecord(id="app_twin", harness="claude-code", folder=folder, title="Twin",
                                   handed_from="app_lead"))
        db.commit()
    live = {
        "app_lead": SimpleNamespace(turn=SimpleNamespace(running=True), asks={}),
        "app_help": SimpleNamespace(turn=SimpleNamespace(running=True), asks={"a1": object()}),
        "app_twin": SimpleNamespace(turn=SimpleNamespace(running=True), asks={}),
    }
    view = BD.cards(engine, SimpleNamespace(live=live), now=NOW)
    lanes = lane_by_id(view)
    assert lanes["tool:app_lead"] == BD.WORKING and lanes["tool:app_help"] == BD.NEEDS_YOU
    assert "tool:app_help" not in view["parents"]
    # A helper in its lead's own lane still nests under it.
    assert view["parents"].get("tool:app_twin") == "tool:app_lead"
    assert view["counts"][BD.NEEDS_YOU] == 1 and view["counts"][BD.WORKING] == 1
    said = BD.words(view)
    assert "Needs you 1" in said and "\"Helper\"" in said
    assert ".." not in said  # each why already ends in its own period


# --------------------------------------------------------------------------- #
# H-1 (25-c review): Local only work, on every kind of card, and as chat's
# reader tells it
# --------------------------------------------------------------------------- #


def test_local_only_work_is_marked_on_each_kind_of_card_and_told_only_as_one(engine, folder, tmp_path):
    """Each card of Local only work carries ``local_only``: a Chat › Code
    session whose setup says so, one whose setup cannot be read (H-18), one
    whose night task was queued inside Local only work, the attempts nested
    under one, a queued night task, and an archived one's open pull request.
    Chat's reader (``told``, with ``hide``) names each only as "A Local only
    task" with its id, in every line of ``words``; ordinary work is named."""
    from iron_jarvis.harness import ci_fix as CI
    from iron_jarvis.harness.night_morning import LOCAL_ONLY_TITLE

    private = session(engine, folder, "Private cart", lines=[passed_line()], setup={"local_only": True})
    changed(engine, private, folder, checked="passed")
    unread = session(engine, folder, "Unread cart", lines=[passed_line()])
    changed(engine, unread, folder, checked="passed")
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, unread)
        r.setup_json = "not json"
        db.add(r)
        db.commit()
    by_night = session(engine, folder, "Quiet night work", git={}, lines=[passed_line()])
    changed(engine, by_night, folder, checked="passed")
    task = N.add_task(engine, folder=folder, words="Do it quietly", local_only=True)
    N.mark_running(engine, task["id"], "2026-11-27")
    N.set_session(engine, task["id"], thread_id=by_night, turn_id="t1")
    attempts = {"items": [{"id": "try1", "label": "Claude", "state": "done"}]}
    council = session(engine, folder, "Private council", setup={"local_only": True},
                      lines=[{"role": "assistant", "turnId": "t1", "content": "", "attempts": attempts}])
    assert SB.note(engine, session_id=council, ref=SB.attempt_ref(council, "t1", "try1"), folder=folder,
                   surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS, unit=SB.UNIT_ATTEMPT)
    queued = N.add_task(engine, folder=folder, words="Queued quietly", local_only=True)
    archived = session(engine, folder, "Archived private", setup={"local_only": True})
    CI.ensure(engine, archived, {"pr_url": "https://example.com/shop/pull/7", "pr_number": "7",
                                 "branch": "ij/archived-private"})
    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, archived)
        r.archived_at = datetime(2026, 11, 28, 11, 0)
        db.add(r)
        db.commit()
    blog = tmp_path / "blog"
    blog.mkdir()
    plain = session(engine, str(blog), "Plain cart", lines=[passed_line()])
    changed(engine, plain, str(blog), checked="passed")
    plain_queued = N.add_task(engine, folder=str(blog), words="Queued plainly")

    view = board(engine)
    by_id = {c["id"]: c for c in view["cards"]}
    kids = [c["id"] for c in view["cards"] if view["parents"].get(c["id"]) == f"code:{council}"]
    marked = [f"code:{private}", f"code:{unread}", f"code:{by_night}", f"code:{council}", *kids,
              f"night:{queued['id']}", f"pr:{archived}"]
    assert len(kids) == 1, view["parents"]
    for cid in marked:
        assert by_id[cid]["local_only"] is True, (cid, by_id[cid])
    for cid in (f"code:{plain}", f"night:{plain_queued['id']}"):
        assert by_id[cid]["local_only"] is False, (cid, by_id[cid])

    secrets = ("Private cart", "Unread cart", "Quiet night work", "Do it quietly", "Private council",
               "Queued quietly", "Archived private", "shop", folder)
    hidden = BD.words(view, hide=True)
    for secret in secrets:
        assert secret not in hidden, (secret, hidden)
    for cid in (f"code:{private}", f"code:{unread}", f"code:{by_night}", f"night:{queued['id']}", f"pr:{archived}"):
        assert f"{LOCAL_ONLY_TITLE} (card {cid})" in hidden, (cid, hidden)
    assert '"Plain cart" (blog)' in hidden and '"Queued plainly" (blog)' in hidden, hidden
    assert BD.LOCAL_ONLY_SEE in hidden, hidden
    # Not hidden (a turn that stays on this network): every name, no stand-in.
    whole = BD.words(view)
    assert '"Private cart" (shop)' in whole and LOCAL_ONLY_TITLE not in whole and BD.LOCAL_ONLY_SEE not in whole
    for cid in marked:
        t = BD.told(by_id[cid], hide=True)
        assert (t["title"], t["folder"], t["folder_name"], t["local_only"]) == (LOCAL_ONLY_TITLE, "", "", True), t
        assert t["why"] in BD._FIXED_WHY or t["why"] in (BD.LOCAL_ONLY_WHY, "Merged into its branch."), t  # noqa: SLF001
        assert BD.told(by_id[cid])["title"] == by_id[cid]["title"]


def test_a_local_only_cards_own_words_stay_home_and_the_boards_fixed_words_are_kept():
    """A why that is not one of the board's own fixed words (a night task's
    notes, a reply's own words) is ``LOCAL_ONLY_WHY``; a merge's branch is
    "its branch"; the fixed words are kept."""
    base = {"id": "code:x", "lane": BD.NEEDS_YOU, "title": "T", "folder": "/f", "folder_name": "f",
            "check": BD.CHECK_FAILED_WORDS, "local_only": True}
    assert BD.told({**base, "why": "The notes say: call Sam about the cart."}, hide=True)["why"] == BD.LOCAL_ONLY_WHY
    assert BD.told({**base, "why": BD.W_TESTS_FAILED}, hide=True)["why"] == BD.W_TESTS_FAILED
    assert BD.told({**base, "why": "Merged into release-sam."}, hide=True)["why"] == "Merged into its branch."
    assert BD.told({**base, "why": BD.W_TESTS_FAILED}, hide=True)["check"] == BD.CHECK_FAILED_WORDS
    # Not Local only, or a turn that may hear it: the card as it is.
    told = BD.told({**base, "local_only": False, "why": "Merged into release-sam."}, hide=True)
    assert told["title"] == "T" and told["why"] == "Merged into release-sam." and "local_only" not in told
