"""Idea 33-c (build-out plan R5.27): later work knows what a recording said.

When the checked notes of a recording handed to a chat are written, that
chat's recap is asked at the NEXT pass (no quiet wait, ONE early try, inside
the recaps' own limits), and its check counts the notes as on record. A
later chat in the same folder is then told the decisions under the
meeting's title, each with its time.

Pinned here, each through the real code (the recording job's own
``write_notes``, the real recap pass, the real work block, the real Undo of
``transcribe_recording``); the models are scripted:

* a later chat in the folder is told the decisions under the meeting's title;
* the recap is asked at the next pass however short and fresh the chat is,
  once, and never while a reply runs or past the daily limit;
* the check counts the notes' times, quoted words and file names as on
  record, and nothing the notes do not hold;
* notes taken back by their Undo, or edited since, hide the recap at once,
  settle the open items it carried, and the pass asks again without them;
* a new chat's first turn counts its notes once the page links it;
* a chat with no recording is asked exactly as before.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import recording as RC
from iron_jarvis.documents import recording_jobs as J
from iron_jarvis.harness import library
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import open_items
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, RECAP_NONE, WorkOpenItem, WorkRecap
from tests._fakes.recordings import LOCAL_CHOICE, NotesModel

pytestmark = pytest.mark.timeout(120)

LINES = [
    RC.Line(0.5, "good morning everyone"),
    RC.Line(70.2, "we decided to move the launch to march"),
    RC.Line(95.0, "i will send the revised plan on friday"),
    RC.Line(110.0, "maria will check the numbers"),
    RC.Line(400.0, "and we agreed to cut the budget in half"),
]

#: The chat the recording was handed to: two lines, a minute old.
HANDED = [
    ("user", "Here is the call from this morning."),
    ("assistant", "I turned it into a transcript and notes; they are in this folder."),
]

#: What the chat's model writes as its recap: two lines the notes hold, one
#: time the notes never give ([01:12] was dropped by the notes' own check),
#: and one quote nobody said.
RECAP_ANSWER = (
    "DECIDED: The launch moves to March [01:10] (meeting)\n"
    "OPEN: Send the revised plan on Friday [01:35], as \"i will send the revised plan on friday\"\n"
    "DECIDED: The budget is cut in half [01:12]\n"
    "DECIDED: Everyone said \"we will hire two people\"\n"
    "DONE: The notes are in meeting notes.md"
)


class _NotesRouter:
    def __init__(self) -> None:
        self.default_provider = "ollama"
        self.manager = None
        self.model = NotesModel()

    def _candidate_order(self):
        return ["ollama"]

    def _safe_available(self, p):
        return p == "ollama"

    async def complete(self, **kw):
        return await self.model.complete(**kw)


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_turn, "GROUNDING_SOFT_S", 60.0)
    app = create_app(str(tmp_path / "home"))
    folder = tmp_path / "Team meetings"
    folder.mkdir()
    s = SimpleNamespace()
    s.app, s.client, s.platform = app, TestClient(app), app.state.platform
    s.engine, s.folder, s.tmp = s.platform.engine, folder, tmp_path
    s.home = Path(s.platform.config.home)
    s.wm = work_map(s.engine, s.home)
    s.calls, s.answer = [], RECAP_ANSWER

    async def fake_complete(**kw):
        s.calls.append(kw)
        return RouteResult(LLMResponse(text=s.answer), kw.get("provider"), kw.get("model") or "")

    s.platform.router.complete = fake_complete
    monkeypatch.setattr(s.platform.providers, "available", lambda name: True, raising=False)
    monkeypatch.setattr(library, "_bill", lambda platform, route, thread_id: None)
    monkeypatch.setattr(J, "notes_choice", lambda r, c, local_only, chat=None: dict(LOCAL_CHOICE))
    R.reset_calls()
    (s.home / R.MARKER).write_text(json.dumps({"since": (utcnow() - timedelta(days=2)).replace(tzinfo=None).isoformat()}))
    return s


def _chat(scene, title="Call with the design team", *, talk=HANDED, minutes_ago=1.0,
          provider="claude-cli", model="sonnet", setup=None) -> str:
    messages = []
    for role, content in talk:
        m = {"role": role, "content": content}
        if role == "assistant":
            m["route"] = {"provider": provider, "model": model, "reason": "default"}
        messages.append(m)
    with session_scope(scene.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages),
                               setup_json=json.dumps({"workspace_dir": str(scene.folder), **(setup or {})}),
                               updated_at=utcnow() - timedelta(minutes=minutes_ago))
        db.add(rec)
        db.commit()
        return rec.id


def _heard(scene, thread_id: str, *, name="meeting.m4a", turn_id="t1") -> J.Job:
    """A recording handed to chat ``thread_id``, heard, its notes still to
    write (the job the real tool makes, at the moment its hearing ended)."""
    t, n = RC.target_paths(scene.folder, name)
    tr = RC.Transcriber(RC.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    state = J.new_state(source=scene.folder / name, sha256="x", workspace=scene.folder, thread_id=thread_id,
                        turn_id=turn_id, local_only=False, transcriber=tr, transcript=t, notes=n)
    state.update({"status": J.STATUS_NOTES, "duration": 420.0, "heard_s": 420.0, "transcript_written": True})
    J.save_lines(scene.home, state["id"], LINES)
    J.save_state(scene.home, state)
    router = _NotesRouter()
    env = J.Env(engine=scene.engine, event_bus=None, config=SimpleNamespace(home=scene.home),
                router_resolver=lambda: router)
    return J.Job(state=state, env=env, transcriber=tr)


def _notes(scene, thread_id: str, **kw) -> J.Job:
    job = _heard(scene, thread_id, **kw)
    asyncio.run(J._notes(job))
    assert job.state["notes_written"] is True and job.state["status"] == J.STATUS_DONE
    return job


def _pass(scene):
    scene.wm.refresh(force=True)
    return asyncio.run(R.pass_once(scene.platform))


def _recap(scene, ref) -> "WorkRecap | None":
    with session_scope(scene.engine) as db:
        row = db.get(WorkRecap, f"chat:{ref}")
        if row is not None:
            db.expunge(row)
        return row


def _block(scene, **kw) -> str:
    scene.wm.refresh(force=True)
    return B.work_block(scene.platform, folder=str(scene.folder), **kw)


def _marker(scene) -> dict:
    return json.loads((scene.home / R.MARKER).read_text(encoding="utf-8"))


def _open_items(scene, ref) -> list:
    with session_scope(scene.engine) as db:
        rows = list(db.exec(select(WorkOpenItem).where(WorkOpenItem.entry_id == f"chat:{ref}")))
        return [(r.text, r.status) for r in rows]


# --------------------------------------------------------------------------- #
# the phase's own promise
# --------------------------------------------------------------------------- #
def test_a_later_chat_in_the_folder_is_told_the_decisions_under_the_meetings_title(scene):
    ref = _chat(scene)
    _notes(scene, ref)
    stats = _pass(scene)
    assert stats["wrote"]["state"] == RECAP_KEPT, stats
    told = _block(scene)
    head = told.index('  From the meeting "meeting" (recorded in meeting.m4a; its notes: meeting notes.md).')
    decided = told.index("  Decided: The launch moves to March [01:10] (meeting)")
    assert told.index("Call with the design team") < head < decided
    assert "  Open: Send the revised plan on Friday [01:35]" in told
    assert "how far into the recording it was said" in told
    assert told.rstrip().endswith(B.RECAP_NOTE)


def test_the_recap_is_asked_at_the_next_pass_with_no_quiet_wait_and_only_once(scene):
    ref = _chat(scene, minutes_ago=0.5)
    _pass(scene)
    assert scene.calls == [] and _recap(scene, ref) is None, "a fresh chat with no recording waits"
    _notes(scene, ref)
    assert ref in _marker(scene)["notes_soon"]
    _pass(scene)
    assert len(scene.calls) == 1
    call = scene.calls[0]
    assert (call["provider"], call["model"]) == ("claude-cli", "sonnet") and call["pin"] is True
    assert ref not in _marker(scene)["notes_soon"], "the one early try is used up"
    _pass(scene)
    _pass(scene)
    assert len(scene.calls) == 1, "settled: never asked again for the same lines and notes"


def test_the_check_counts_the_notes_as_on_record_and_nothing_more(scene):
    ref = _chat(scene)
    job = _notes(scene, ref)
    _pass(scene)
    said = scene.calls[0]["messages"][0].content
    notes_text = Path(job.state["notes"]).read_text(encoding="utf-8").strip()
    assert said.index("[BEGIN CONVERSATION") < said.index('[NOTES OF THE RECORDING "meeting.m4a"') \
        < said.index(notes_text) < said.index("[END CONVERSATION]"), "the notes are data inside the fence"
    assert R.MEETING_ASK in said
    row = _recap(scene, ref)
    assert row.text.split("\n") == [
        "Decided: The launch moves to March [01:10] (meeting)",
        'Open: Send the revised plan on Friday [01:35], as "i will send the revised plan on friday"',
        "Done: The notes are in meeting notes.md",
    ]
    assert row.dropped == 2, "a time the notes never give, and a quote nobody said"
    assert [m["notes"] for m in json.loads(row.notes_json)] == [job.state["notes"]]
    assert ("Send the revised plan on Friday [01:35], as \"i will send the revised plan on friday\"",
            "open") in _open_items(scene, ref)


def test_the_early_try_waits_for_a_running_reply_and_the_daily_limit(scene, monkeypatch):
    ref = _chat(scene)
    _notes(scene, ref)
    real = R._running_threads
    monkeypatch.setattr(R, "_running_threads", lambda platform: {ref})
    _pass(scene)
    assert scene.calls == [] and ref in _marker(scene)["notes_soon"], "the reply is running: it waits"
    monkeypatch.setattr(R, "_running_threads", real)
    R.reset_calls()
    counted = R.calls_today
    monkeypatch.setattr(R, "calls_today", lambda home=None, now=None: R.RECAPS_PER_DAY)
    assert _pass(scene) == {"skipped": "daily limit"}
    assert scene.calls == [] and ref in _marker(scene)["notes_soon"], "inside the daily limit"
    monkeypatch.setattr(R, "calls_today", counted)
    _pass(scene)
    assert len(scene.calls) == 1


@pytest.mark.parametrize("case", ["pay per use", "local only", "demo model", "recaps off", "emergency stop"])
def test_the_early_try_keeps_every_rule_of_who_writes_a_recap(scene, monkeypatch, case):
    kw = {}
    if case == "pay per use":
        monkeypatch.setattr(R, "_bills_per_use", lambda platform, provider, model: True)
    elif case == "local only":
        monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: False)
        kw["setup"] = {"local_only": True}
    elif case == "demo model":
        kw.update(provider="mock", model="mock")
    elif case == "recaps off":
        scene.platform.config.work_recaps = False
    else:
        scene.platform.config.autonomy_kill_switch = True
    ref = _chat(scene, **kw)
    _notes(scene, ref)
    _pass(scene)
    assert scene.calls == [], f"{case}: the notes are never sent for a recap"
    assert "From the meeting" not in _block(scene)
    if case in ("pay per use", "local only", "demo model"):
        assert _recap(scene, ref).reason == {"pay per use": R.WHY_PAY, "local only": R.WHY_LOCAL_ONLY,
                                             "demo model": R.WHY_DEMO}[case]


def test_notes_taken_back_hide_the_recap_settle_its_items_and_it_is_asked_again(scene):
    from iron_jarvis.documents.recording_tools import TranscribeRecordingTool
    from iron_jarvis.tools.base import ToolContext

    ref = _chat(scene, minutes_ago=30.0)  # quiet: only the notes change below
    job = _notes(scene, ref)
    _pass(scene)
    assert "  Decided: The launch moves to March [01:10]" in _block(scene)
    assert any(status == "open" for _t, status in _open_items(scene, ref))
    tool = TranscribeRecordingTool(router_resolver=lambda: None)
    ctx = ToolContext(workspace=scene.folder, session_id="chat", agent_run_id="chat",
                      config=SimpleNamespace(home=scene.home), event_bus=None, engine=scene.engine)
    undo = {"pre_inline": json.dumps({"paths": [], "mode": "raw", "sha256": {}, "recording_id": job.id})}
    out = asyncio.run(tool.revert(undo, ctx))
    assert out.ok and not Path(job.state["notes"]).exists()
    assert _recap(scene, ref).reason == R.WHY_NOTES_GONE, "taken away by the Undo itself"
    told = _block(scene)
    assert "Decided:" not in told and "From the meeting" not in told, "taken back: never told again"
    assert "Call with the design team" in told, "the chat itself is still listed"
    assert all(status != "open" for _t, status in _open_items(scene, ref)), "its items are settled at once"
    _pass(scene)
    row = _recap(scene, ref)
    assert row.state == RECAP_NONE and row.reason == R.WHY_SHORT and row.notes_json == "", \
        "the same lines without the notes are looked at again: the two-line chat alone is too short"


def test_an_edited_notes_file_is_no_longer_the_record(scene):
    ref = _chat(scene, talk=HANDED + [("user", "Thanks, what did Maria take on?"),
                                      ("assistant", "Maria will check the numbers.")])
    job = _notes(scene, ref)
    _pass(scene)
    assert "From the meeting" in _block(scene)
    notes = Path(job.state["notes"])
    notes.write_text(notes.read_text(encoding="utf-8") + "\n- [02:00] Something added by hand.\n",
                     encoding="utf-8")
    told = _block(scene)
    assert "From the meeting" not in told and "Decided:" not in told
    scene.answer = "DONE: Maria will check the numbers"
    R.reset_calls()
    R._WAITING.clear()
    with session_scope(scene.engine) as db:
        row = db.get(WorkRecap, f"chat:{ref}")
        row.created_at = utcnow().replace(tzinfo=None) - timedelta(hours=2)
        db.add(row)
        db.commit()
    with session_scope(scene.engine) as db:
        rec = db.get(ChatThreadRecord, ref)
        rec.updated_at = utcnow() - timedelta(minutes=30)
        db.add(rec)
        db.commit()
    _pass(scene)
    assert len(scene.calls) == 2
    said = scene.calls[1]["messages"][0].content
    assert "NOTES OF THE RECORDING" not in said and R.MEETING_ASK not in said
    row = _recap(scene, ref)
    assert row.state == RECAP_KEPT and row.notes_json == "" and "From the meeting" not in _block(scene)
    assert all(status != "open" for _t, status in _open_items(scene, ref)), \
        "the rewritten recap no longer lists the notes' item"


@pytest.mark.parametrize("swept", [True, False], ids=["the sweep", "the chat's own pass"])
def test_notes_removed_by_hand_end_the_recap_and_settle_its_items_at_the_next_pass(scene, swept):
    ref = _chat(scene, minutes_ago=30.0)
    job = _notes(scene, ref)
    _pass(scene)
    assert any(status == "open" for _t, status in _open_items(scene, ref))
    Path(job.state["notes"]).unlink()
    assert "From the meeting" not in _block(scene)
    R.reset_calls()
    if not swept:
        R._SWEPT_AT[:] = [R.time.monotonic()]  # the sweep ran a moment ago: the chat's pass meets it
    _pass(scene)
    row = _recap(scene, ref)
    assert row.state == RECAP_NONE and row.reason == R.WHY_SHORT
    assert all(status != "open" for _t, status in _open_items(scene, ref)), \
        "the recap that carried them is gone: its items are settled in the same write"


@pytest.mark.parametrize("limit_reached", [False, True], ids=["a pass", "a pass at the daily limit"])
def test_an_old_chats_notes_edited_by_hand_settle_its_items_at_the_sweep(scene, monkeypatch, limit_reached):
    ref = _chat(scene)
    job = _notes(scene, ref)
    _pass(scene)
    old = utcnow() - timedelta(days=R.LOOK_BACK_DAYS + 6)
    with session_scope(scene.engine) as db:
        rec = db.get(ChatThreadRecord, ref)
        rec.updated_at = old
        db.add(rec)
        row = db.get(WorkRecap, f"chat:{ref}")
        row.source_updated = R.stamp_of(old)
        db.add(row)
        db.commit()
    assert "From the meeting" in _block(scene), "an old chat's recap is still told"
    notes = Path(job.state["notes"])
    notes.write_text(notes.read_text(encoding="utf-8").replace("March", "April"), encoding="utf-8")
    assert "From the meeting" not in _block(scene)
    R.reset_calls()
    if limit_reached:
        monkeypatch.setattr(R, "calls_today", lambda home: R.RECAPS_PER_DAY)
    _pass(scene)
    row = _recap(scene, ref)
    assert row.state == RECAP_NONE and row.reason == R.WHY_NOTES_GONE and row.text == ""
    assert all(status != "open" for _t, status in _open_items(scene, ref))
    assert len(scene.calls) == 1, "too old to be asked again: nothing is sent"


def test_notes_written_soon_after_a_recap_are_asked_about_without_the_hour(scene):
    ref = _chat(scene, talk=HANDED + [("user", "Thanks, what did Maria take on?"),
                                      ("assistant", "Maria will check the numbers.")], minutes_ago=30.0)
    scene.answer = "DONE: Maria will check the numbers"
    _pass(scene)
    assert _recap(scene, ref).state == RECAP_KEPT and len(scene.calls) == 1
    scene.answer = RECAP_ANSWER
    _notes(scene, ref)
    _pass(scene)
    assert len(scene.calls) == 2, "the early try is not held back by the hour since the last recap"
    assert "From the meeting" in _block(scene)


def test_a_new_chats_first_turn_counts_its_notes_once_the_page_links_it(scene):
    job = _heard(scene, "", turn_id="turn_new")
    asyncio.run(J._notes(job))
    assert "recordings" not in _marker(scene), "no chat yet: nothing is told"
    ref = _chat(scene)
    J._track(job)
    try:
        assert asyncio.run(J.home_turn(job.env, "turn_new", ref)) == 1
    finally:
        J._LIVE.pop(job.id, None)
    marker = _marker(scene)
    assert [e["id"] for e in marker["recordings"][ref]] == [job.id] and ref in marker["notes_soon"]
    _pass(scene)
    assert _recap(scene, ref).state == RECAP_KEPT


# --------------------------------------------------------------------------- #
# nothing changes for a chat with no recording
# --------------------------------------------------------------------------- #
def test_a_chat_with_no_recording_is_asked_exactly_as_before(scene):
    other = _chat(scene, "Another chat", minutes_ago=30.0)
    ref = _chat(scene)
    _notes(scene, ref)
    _pass(scene)
    _pass(scene)
    assert len(scene.calls) == 1, "only the chat whose notes were written is asked"
    assert _recap(scene, other).reason == R.WHY_SHORT, "two lines and no recording: too short, as before"
    lines = R.lines_of([{"role": "user", "content": "hello"}])
    shown = R.transcript_text(lines)
    assert R.MEETING_ASK not in R.build_prompt(shown, [])
    assert R.build_prompt(shown, []) == R.build_prompt(shown, [], meetings=False)
    assert R.meetings_key([]) == "" and R.meetings_json([]) == ""


def test_the_marker_keeps_a_bounded_record_under_its_lock(scene, monkeypatch):
    monkeypatch.setattr(R, "RECORDINGS_PER_CHAT", 2)
    monkeypatch.setattr(R, "RECORDING_CHATS", 2)
    sha = "a" * 64
    for n in range(3):
        assert R.notes_kept(scene.home, "chat1", {"id": f"rec_{n}", "name": "m.m4a", "notes": "x", "sha": sha})
    assert [e["id"] for e in R.recordings_by_chat(scene.home)["chat1"]] == ["rec_1", "rec_2"]
    R.notes_kept(scene.home, "chat2", {"id": "rec_9", "name": "m.m4a", "notes": "x", "sha": sha})
    R.notes_kept(scene.home, "chat3", {"id": "rec_9", "name": "m.m4a", "notes": "x", "sha": sha})
    assert set(R.recordings_by_chat(scene.home)) == {"chat2", "chat3"}
    assert not R.notes_kept(scene.home, "chat4", {"id": "rec_1", "notes": "x", "sha": "short"})
    assert not R.notes_kept(scene.home, "", {"id": "rec_1", "notes": "x", "sha": sha})
    old = (utcnow() - timedelta(days=R.SOON_DAYS + 1)).replace(tzinfo=None)
    R.notes_kept(scene.home, "chat5", {"id": "rec_5", "name": "m.m4a", "notes": "x", "sha": sha}, now=old)
    assert "chat5" not in R.soon_refs(scene.home), "a flag the pass never used is dropped in time"
    assert "chat5" not in _marker(scene)["notes_soon"]


# --------------------------------------------------------------------------- #
# review: only the lines from the notes are told as the meeting's
# --------------------------------------------------------------------------- #
CHAT_TOO = HANDED + [("user", "Let's not call Bob; we'll email him instead."),
                     ("assistant", "Agreed: we will email Bob instead of calling.")]


def test_a_line_decided_in_the_chat_is_never_told_as_said_in_the_meeting(scene):
    ref = _chat(scene, talk=CHAT_TOO)
    _notes(scene, ref)
    scene.answer = "DECIDED: We will email Bob instead of calling\n" + RECAP_ANSWER
    _pass(scene)
    assert "Decided: We will email Bob instead of calling" in _recap(scene, ref).text
    told = _block(scene)
    head = told.index('  From the meeting "meeting" (recorded in meeting.m4a; its notes: meeting notes.md).')
    assert told.index("  Decided: We will email Bob instead of calling") < head, "the chat's own decision"
    assert told.index("  Done: The notes are in meeting notes.md") < head, "no time from the notes: the chat's"
    assert head < told.index("  Decided: The launch moves to March [01:10] (meeting)")
    assert head < told.index("  Open: Send the revised plan on Friday [01:35]")


def test_a_recap_with_no_line_from_the_notes_has_no_meeting_heading(scene):
    ref = _chat(scene, talk=CHAT_TOO)
    _notes(scene, ref)
    scene.answer = "DECIDED: We will email Bob instead of calling"
    _pass(scene)
    told = _block(scene)
    assert "  Decided: We will email Bob instead of calling" in told
    assert "From the meeting" not in told


def test_the_reply_is_told_which_recording_each_time_was_said_in(scene):
    ref = _chat(scene)
    job = _notes(scene, ref)
    _pass(scene)
    scene.wm.refresh(force=True)
    text, items = B.work_block_with_rows(scene.platform, folder=str(scene.folder))
    assert "From the meeting" in text
    recap = [i for i in items if i["kind"] == "recap"]
    assert len(recap) == 1
    assert recap[0]["minutes"] == [{"recording": job.id, "seconds": 70}, {"recording": job.id, "seconds": 95}]


def test_a_time_two_recordings_give_names_no_one_recording(scene):
    ref = _chat(scene)
    first = _notes(scene, ref, name="monday.m4a")
    second = _notes(scene, ref, name="tuesday.m4a")
    _pass(scene)
    scene.wm.refresh(force=True)
    text, items = B.work_block_with_rows(scene.platform, folder=str(scene.folder))
    assert 'From the meetings "tuesday"' in text and '"monday"' in text
    recap = [i for i in items if i["kind"] == "recap"][0]
    assert {first.id, second.id}.isdisjoint({m["recording"] for m in recap.get("minutes") or []}), \
        "both notes give [01:10] and [01:35]: which recording would play is not known"


@pytest.mark.parametrize("off", ["recaps off", "emergency stop"])
def test_notes_removed_while_recaps_are_off_settle_its_items_at_the_next_pass(scene, off):
    ref = _chat(scene, minutes_ago=30.0)
    job = _notes(scene, ref)
    _pass(scene)
    assert any(status == "open" for _t, status in _open_items(scene, ref))
    if off == "recaps off":
        scene.platform.config.work_recaps = False
    else:
        scene.platform.config.autonomy_kill_switch = True
    Path(job.state["notes"]).unlink()
    R.reset_calls()
    _pass(scene)
    row = _recap(scene, ref)
    assert row.state == RECAP_NONE and row.reason == R.WHY_NOTES_GONE
    assert all(status != "open" for _t, status in _open_items(scene, ref))
    assert len(scene.calls) == 1, "nothing is sent while recaps are off or stopped"


def test_notes_taken_back_while_the_recap_is_being_written_are_never_kept(scene):
    ref = _chat(scene, minutes_ago=30.0)
    job = _notes(scene, ref)

    async def undo_meanwhile(**kw):
        # The Undo lands while the recap's model is being asked.
        scene.calls.append(kw)
        Path(job.state["notes"]).unlink()
        assert R.notes_taken_back(scene.engine, ref) == 0, "nothing kept yet to take away"
        return RouteResult(LLMResponse(text=RECAP_ANSWER), kw.get("provider"), kw.get("model") or "")

    scene.platform.router.complete = undo_meanwhile
    _pass(scene)
    assert len(scene.calls) == 1
    row = _recap(scene, ref)
    assert row.state == RECAP_NONE and row.reason == R.WHY_NOTES_GONE and row.text == ""
    assert _open_items(scene, ref) == [] or all(status != "open" for _t, status in _open_items(scene, ref))
    assert "From the meeting" not in _block(scene) and "Decided:" not in _block(scene)
