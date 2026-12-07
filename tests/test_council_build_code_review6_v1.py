"""Next leaps 23-c review 6 — A COUNCIL'S CARD STAYS WITHIN REACH WHILE ITS
ATTEMPTS ARE IN THEIR FOLDERS (``harness/council_hosts``: ``rewind_refusal``,
``branched_line``, ``clear_for_delete``'s archive, ``sweep_orphans``;
``hosted/events.ALWAYS_KEPT``).

A Build › Code session's ``council`` line is the ONLY place its council's
card (Keep, Discard all) is drawn from. Every way that line can leave the
session's conversation while the session stays, and what each does:

* **Rewind to here** (the REAL ``branching.rewind`` through the REAL route
  and the REAL ``HostedService``): a rewind to a message before the line is
  refused, nothing changed, while that council works, keeps or discards, and
  while its attempts are still in their folders; after Discard all it goes;
* **the log's own trim** and **its retry bound while the disk refuses
  writes** (``EventLog._bound`` / ``_write_failed``): a council's line is
  never one that goes;
* **Branch from here**: the branch holds a notice where the line was (its
  card stays with the original, where it is read and pressed);
* **the view's newest events** (no change): a line older than them is
  reached by Load earlier, and its card read.

And the two gaps of a deleted session: its delete archives the sessions the
council's coding tools worked in BEFORE their folders move; a host whose
session is gone (the daemon stopped inside that delete) is tidied at the
next start, never one whose card still knows an attempt's folder.

Real git in a scratch repository; the council's tool seats are the 23-a
stand-ins; the Build › Code session is a stand-in while the council runs and
the REAL service for the rewind, the branch, the view and the delete.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.core import db as DB
from iron_jarvis.daemon.routes import build as RB
from iron_jarvis.daemon.routes import build_git as BG
from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import sessions as S
from iron_jarvis.hosted import branching as BR
from iron_jarvis.hosted import events as E
from iron_jarvis.hosted import history as HIST
from iron_jarvis.hosted import store
from iron_jarvis.hosted.events import EventLog, make
from tests.test_build_app_branch_v14410 import _claude_transcript
from tests.test_build_attempts_v1397 import World, wire_models
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_build_code_review5_v1 import a_council_with_its_card, attempt_folders, real_service, start
from tests.test_council_build_code_v1 import (
    EARLIER,
    TASK,
    card_when_done,
    codex_session,
    host_tools,
    until,
)
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    SCRIPTS,
    SEATS,
    _isolated,
    app,
    enable,
    fake,
    repo,
)
from tests.test_second_review_hosted_kept_v1510 import _disk, _lines, _quiet

pytestmark = [pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed"),
              pytest.mark.timeout(600)]

CODEX = [{"tool": "codex"}]


@pytest.fixture()
def claude_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "claude-home"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def as_claude(app, stand_in: Any, sid: str, claude_home: Path) -> str:
    """The session becomes a Claude Code one that can rewind (its id, its
    first message's reference, Claude Code's own transcript): the ``at`` of
    that first message, which is BEFORE the council's line."""
    engine = app.state.platform.engine
    stand_in.live[sid].log.flush()
    hid = str(uuid.uuid4())
    store.update(engine, sid, harness="claude-code", harness_session_id=hid)
    [at] = [e["at"] for e in BR._log_events(app.state.platform.config.home, sid) if e.get("type") == "user"]
    ref = str(uuid.uuid4())
    BR.note_sent(app.state.platform.config.home, sid, at, ref, hid, EARLIER)
    _claude_transcript(claude_home, hid, [ref])
    return at


def lines_of(app, sid: str) -> list[dict]:
    return [e for e in BR._log_events(app.state.platform.config.home, sid) if e.get("type") == H.EVENT]


def rewound_copies(app, sid: str) -> list[Path]:
    """The copies a rewind keeps of the log BEFORE it cuts anything."""
    return list((Path(app.state.platform.config.home) / "trash").glob(f"*/hosted-rewind/{sid}"))


# --------------------------------------------------------------------------- #
# Rewind to here
# --------------------------------------------------------------------------- #


async def test_a_rewind_past_a_councils_line_waits_while_its_attempts_are_in_their_folders(
    app, fake, repo, monkeypatch, claude_home,
):
    stand_in, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    engine = app.state.platform.engine
    sid, host_id, turn = row.id, started["thread"], started["turn"]
    [(_label, folder, _branch)] = attempt_folders(card)
    at = as_claude(app, stand_in, sid, claude_home)
    assert len(lines_of(app, sid)) == 1
    real = real_service(app)
    read = f"/build/app/sessions/{sid}/council?thread={host_id}&turn={turn}"

    # The REAL route and rewind: refused in words, nothing changed — the
    # line, the host, the copy, the card, the session's id; no copy of the
    # log was even taken, and the claim is let go.
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
    assert (status, body.get("detail")) == (409, H.REWIND_ATTEMPTS.format(names="Codex")), body
    assert len(lines_of(app, sid)) == 1
    assert S.get_row(engine, host_id) is not None and folder.is_dir()
    assert store.get(engine, sid).harness_session_id and rewound_copies(app, sid) == []
    assert real.live[sid].claim == ""
    status, got = await asgi(app, "GET", read)
    assert status == 200 and got["card"] is not None

    # Discard all on the card: the copy goes to the trash; now the rewind goes.
    status, out = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/discard",
                             {"thread": host_id, "turn_id": turn})
    assert status == 200 and out["discarded"] == ["try1"], out
    assert not folder.exists()
    status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
    assert status == 200, body
    assert lines_of(app, sid) == []
    assert len(rewound_copies(app, sid)) == 1


async def test_a_rewind_while_the_council_works_keeps_or_discards_is_refused_and_nothing_changes(
    app, fake, repo, monkeypatch, claude_home,
):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    stand_in = host_tools(app, SCRIPTS, hang=("codex",))
    row = codex_session(app, stand_in, repo)
    sid = row.id
    status, card = await asgi(app, "POST", f"/build/app/sessions/{sid}/council/plan", {"task": TASK, "seats": CODEX})
    assert status == 200, card
    status, started = await start(app, sid, card["plan_id"])
    assert status == 200, started
    host_id, turn = started["thread"], started["turn"]
    await until(lambda: len(stand_in.turns) == 1)
    [folder] = [Path(c["folder"]) for c in stand_in.created]
    at = as_claude(app, stand_in, sid, claude_home)
    real = real_service(app)

    async def rewind_refused(words: str) -> None:
        # The REAL route, rewind and service (the council keeps running on
        # the stand-in tools meanwhile).
        app.state.platform.hosted = real
        try:
            status, body = await asgi(app, "POST", f"/build/app/sessions/{sid}/rewind", {"to": at})
        finally:
            app.state.platform.hosted = stand_in
        assert (status, body.get("detail")) == (409, words), body
        assert len(lines_of(app, sid)) == 1 and rewound_copies(app, sid) == []
        assert folder.is_dir() and real.live[sid].claim == ""

    # The council works: its tool seat is still replying, so it has no card yet.
    await rewind_refused(H.COUNCIL_WORKING.format(nothing=H.NOTHING_CHANGED_TAIL))
    assert RB._running_turn(stand_in, host_id) == turn, "the council still works"
    status, _ = await asgi(app, "POST", f"/chat/turns/{turn}/stop", {})
    assert status == 200
    await card_when_done(app, sid, host_id, turn)
    # Keep or Discard all lands on the council's session.
    BG._GIT_ACTING.add(host_id)
    try:
        await rewind_refused(H.COUNCIL_ACTING.format(nothing=H.NOTHING_CHANGED_TAIL))
    finally:
        BG._GIT_ACTING.discard(host_id)
    # Ended, with its attempt still in its folder.
    await rewind_refused(H.REWIND_ATTEMPTS.format(names="Codex"))


async def test_a_card_that_cannot_be_read_refuses_the_rewind(app, fake, repo, monkeypatch, claude_home):
    stand_in, row, started, _card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    at = as_claude(app, stand_in, row.id, claude_home)
    real_service(app)

    def unreadable(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("the council's card could not be read")

    monkeypatch.setattr(A, "live_items", unreadable)
    status, body = await asgi(app, "POST", f"/build/app/sessions/{row.id}/rewind", {"to": at})
    assert (status, body.get("detail")) == (409, H.REWIND_UNSURE), body
    assert len(lines_of(app, row.id)) == 1


# --------------------------------------------------------------------------- #
# Branch from here, and the view's newest events
# --------------------------------------------------------------------------- #


async def test_a_branch_holds_a_notice_where_the_councils_line_was_and_the_card_stays_with_the_original(
    app, fake, repo, monkeypatch, claude_home,
):
    stand_in, row, started, _card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    sid, host_id, turn = row.id, started["thread"], started["turn"]
    as_claude(app, stand_in, sid, claude_home)
    [line] = lines_of(app, sid)
    real_service(app)
    status, out = await asgi(app, "POST", f"/build/app/sessions/{sid}/fork", {})
    assert status == 201, out
    new = out["session"]["id"]
    events = BR._log_events(app.state.platform.config.home, new)
    assert [e for e in events if e.get("type") == H.EVENT] == []
    assert {"type": "notice", "at": line["at"], "text": H.BRANCHED} in events
    # The original keeps its line, and its card is read and pressed there.
    assert lines_of(app, sid) == [line]
    status, got = await asgi(app, "GET", f"/build/app/sessions/{sid}/council?thread={host_id}&turn={turn}")
    assert status == 200 and got["card"] is not None
    status, got = await asgi(app, "GET", f"/build/app/sessions/{new}/council?thread={host_id}&turn={turn}")
    assert (status, got.get("detail")) == (404, H.NOT_HOSTED)


async def test_a_councils_line_older_than_the_view_is_reached_by_load_earlier(app, fake, repo, monkeypatch):
    stand_in, row, started, _card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    sid, host_id, turn = row.id, started["thread"], started["turn"]
    for i in range(30):
        stand_in.live[sid].log.append(make("notice", text=f"later {i}"))
    stand_in.live[sid].log.flush()
    real_service(app)
    status, view = await asgi(app, "GET", f"/build/app/sessions/{sid}?limit=10")
    assert status == 200, view
    assert [e for e in view["events"] if e.get("type") == H.EVENT] == [] and view["older"]
    status, page = await asgi(app, "GET", f"/build/app/sessions/{sid}/events?before={view['older']}&limit=500")
    assert status == 200, page
    assert [(e["thread"], e["turn"]) for e in page["events"] if e.get("type") == H.EVENT] == [(host_id, turn)]
    status, got = await asgi(app, "GET", f"/build/app/sessions/{sid}/council?thread={host_id}&turn={turn}")
    assert status == 200 and got["card"] is not None


def test_a_tool_switch_rewrite_keeps_every_line_of_the_log():
    """``tool_switch._keep_outside_history`` writes the log merged with the
    tool's own transcript: the merge only ADDS the transcript's entries."""
    log_events = [make("user", text="one", turn="t1"), make(H.EVENT, thread="chat_x", turn="bt_1", task="t"),
                  make("notice", text="after")]
    transcript = [{"type": "user", "at": "2020-01-01T00:00:00Z", "text": "from the tool"}]
    merged = HIST.merge_transcript(log_events, transcript)
    assert [e for e in merged if e.get("type") == H.EVENT] == [log_events[1]]


# --------------------------------------------------------------------------- #
# the log's own bounds
# --------------------------------------------------------------------------- #


def test_the_logs_trim_never_drops_a_councils_line(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "MAX_LINES", 5)
    log_ = _quiet(EventLog(tmp_path, "s1"))
    log_.append(make("notice", text="n0"))
    log_.append(make(H.EVENT, thread="chat_x", turn="bt_1", task="a task"))
    log_.flush()
    for i in range(1, 13):
        log_.append(make("notice", text=f"n{i}"))
        log_.flush()
    events, total, dropped = log_.read()
    kinds = [e["type"] for e in events]
    assert kinds[0] == H.EVENT and kinds.count(H.EVENT) == 1, kinds
    assert total <= E.MAX_LINES + 1 and events[-1]["text"] == "n12"
    assert dropped == 14 - total, (dropped, total)  # 14 lines written


def test_the_retry_bound_while_the_disk_refuses_writes_never_drops_a_councils_line(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "MAX_LINES", 5)
    log_ = _quiet(EventLog(tmp_path, "s1"))
    disk = _disk(monkeypatch, log_)
    log_.append(make(H.EVENT, thread="chat_x", turn="bt_1", task="a task"))
    for i in range(40):
        log_.append(make("notice", text=f"n{i}"))
        if i % 10 == 9:
            log_.flush()
    waiting = [r.get("type") for r in log_._pending]
    assert waiting.count(H.EVENT) == 1, waiting
    # 40 notices, the council's line and the one "could not save" notice went
    # in: the line is not counted as lost.
    assert log_._lost == 42 - len(log_._pending), (log_._lost, len(log_._pending))
    disk.full = False
    log_.flush()
    log_.flush()
    assert [r for r in _lines(log_.path) if r.get("type") == H.EVENT][0]["turn"] == "bt_1"


# --------------------------------------------------------------------------- #
# a deleted session: the seats' sessions, and a host left by a cut-off delete
# --------------------------------------------------------------------------- #


async def test_the_delete_archives_the_councils_tool_sessions_before_their_folders_move(
    app, fake, repo, monkeypatch,
):
    _svc, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, SEATS)
    engine = app.state.platform.engine
    seats = {str(it["session"]): str(it["label"]) for it in card["items"] if it.get("session")}
    assert len(seats) == 2, card["items"]
    real = real_service(app)
    folder_then: dict[str, bool] = {}
    real_archive = real.archive

    async def archive(sid: str, archived: bool = True) -> dict:
        folder_then[sid] = Path(store.get(engine, sid).folder).is_dir()
        return await real_archive(sid, archived)

    real.archive = archive
    status, out = await asgi(app, "DELETE", f"/build/app/sessions/{row.id}")
    assert status == 200, out
    assert folder_then == {sid: True for sid in seats}, "archived after its folder moved, or not at all"
    for sid in seats:
        assert store.get(engine, sid).archived_at is not None
        assert not Path(store.get(engine, sid).folder).exists()
    assert S.get_row(engine, started["thread"]) is None


async def test_a_host_whose_session_is_gone_is_tidied_and_one_that_knows_a_folder_is_kept(
    app, fake, repo, monkeypatch,
):
    stand_in, row, started, card = await a_council_with_its_card(app, monkeypatch, repo, CODEX)
    platform = app.state.platform
    engine = platform.engine
    [(_label, folder, _branch)] = attempt_folders(card)
    knows = started["thread"]
    plain = codex_session(app, stand_in, repo)
    plain_host = (await asyncio.to_thread(H.host_for, engine, plain)).id
    stays = codex_session(app, stand_in, repo)
    stays_host = (await asyncio.to_thread(H.host_for, engine, stays)).id
    # The daemon stopped right after each delete took the session's row.
    store.delete(engine, row.id)
    store.delete(engine, plain.id)

    # Nothing while the database is set aside (its rows may come back).
    home = Path(platform.config.home)
    DB.write_set_aside_marker(home, home / "ironjarvis.db.corrupt-x", "test")
    assert await asyncio.to_thread(H.sweep_orphans, platform) == 0
    assert S.get_row(engine, plain_host) is not None
    assert DB.answer_set_aside_marker(home, "kept_fresh")
    assert await asyncio.to_thread(H.sweep_orphans, platform) == 1
    assert S.get_row(engine, plain_host) is None
    # Its card still knows the attempt's folder: kept (only a delete moves it).
    assert S.get_row(engine, knows) is not None and folder.is_dir()
    assert S.get_row(engine, stays_host) is not None
    # Once nothing is in its folders any more, it goes at the next start.
    assert await asyncio.to_thread(A.discard_for_delete, platform, S.get_row(engine, knows)) == ""
    assert await asyncio.to_thread(H.sweep_orphans, platform) == 1
    assert S.get_row(engine, knows) is None and S.get_row(engine, stays_host) is not None
    assert await asyncio.to_thread(H.sweep_orphans, platform) == 0


def test_a_pc_with_no_council_host_reads_nothing_else_and_says_nothing(app, monkeypatch, caplog):
    def unread(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("the Build › Code rows were read")

    monkeypatch.setattr(store, "all_ids", unread)
    caplog.set_level("INFO")
    assert H.sweep_orphans(app.state.platform) == 0
    assert not [r for r in caplog.records if r.name.endswith("council_hosts")], caplog.text


def test_the_daemons_start_runs_the_sweep():
    src = (Path(__file__).resolve().parents[1] / "src" / "iron_jarvis" / "daemon" / "app.py").read_text(
        encoding="utf-8").replace("\r\n", "\n")
    assert ('bg_tasks["council_hosts"] = asyncio.create_task(asyncio.to_thread(_sweep_council_hosts, platform))'
            in src)
    assert "from ..harness.council_hosts import sweep_orphans as _sweep_council_hosts" in src
