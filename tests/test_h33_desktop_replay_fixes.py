"""H-33 part B (35-c's validator): a recorded task run with nobody there.

Through the real platform (the real registry, grants, programs' store and
the schedule's own door), with a pretend program
(``_fakes/desktop_task.FakeDesk``): nothing on this PC is read or touched.

* B1: Settings › Programs' Turn off (and a switch, the never list) takes
  back EVERY schedule's yes for that program, so each needs its own Allow
  again. Before, only the program's flag went, and the next Allow on ONE
  schedule turned it on again under every other schedule's old yes.
* B2: a box whose text could not be read is never typed over: the run
  stops Needs you. Before, a failed read was taken as an empty box.
* B3: the words for a box that holds other text name the window, say it may
  be another file of the same name, and never advise emptying it.
* B4: a check the task's own typing, or the title of the window it starts
  in, already satisfies is refused when the task is saved.
* B5: a program of the same name in another place is never vouched for.
* B6: Emergency stop, on when the recorded task's tool starts, wins over
  everything else, before the task is even read.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from iron_jarvis import desktop_worker as W
from iron_jarvis.browser import replay as BR
from iron_jarvis.desktop import recording as REC
from iron_jarvis.desktop import replay as DR
from iron_jarvis.desktop.tools import render

from ._fakes import desktop_task as T
from ._fakes.desktop_host import stop_control

OTHER = "daily-note"
OTHER_TASK = "Daily note"


@pytest.fixture
def desk(platform, monkeypatch):
    desk = T.install(monkeypatch, T.FakeDesk())
    stop_control(platform.event_bus)
    T.allow_acting(platform)
    yield desk
    with DR._LIVE_LOCK:
        DR._LIVE.clear()
    REC._reset_for_tests()


def _live(platform, schedule: str) -> list[Any]:
    return [g for g in platform.grants.list("schedule") if g.scope_id == schedule and g.tool == DR.REPLAY_TOOL]


def _two_schedules(platform, tmp_path) -> None:
    """Two schedules, each with its own recorded task in Notepad, each
    allowed with its own two presses."""
    T.save_default(platform, tmp_path)
    T.add_schedule(platform)
    T.allow(platform)
    T.save_default(platform, tmp_path, name=OTHER_TASK)
    T.add_schedule(platform, schedule=OTHER, task=OTHER_TASK)
    T.allow(platform, OTHER)
    assert _live(platform, T.SCHEDULE) and _live(platform, OTHER)


def _fresh(desk) -> None:
    desk.windows = [dict(T.NOTEPAD)]
    desk.nodes = T.nodes()
    desk.acts.clear()
    desk.asks.clear()


# --------------------------------------------------------------------------- #
# B1: Turn off takes back every schedule's yes for that program
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("how", ["turn_off", "read", "off", "never"])
def test_taking_a_programs_yes_back_takes_back_every_schedules_yes_for_it(platform, desk, tmp_path, how):
    """Turned off (Settings › Programs' Turn off, a switch, the never list):
    the Allow on ONE schedule afterwards does not bring the other's back.
    That schedule asks again (Needs you) and nothing is done in Notepad."""
    _two_schedules(platform, tmp_path)
    store = platform.desktop_programs
    if how == "turn_off":
        store.unattended_off(T.NOTEPAD["path"])
    elif how == "never":
        store.never_add("notepad.exe")
    else:
        store.switch(T.NOTEPAD["path"], how)
    assert _live(platform, T.SCHEDULE) == [] and _live(platform, OTHER) == []
    if how == "never":
        return  # Jarvis may not act in it at all any more: nothing can be allowed.
    if how != "turn_off":
        store.switch(T.NOTEPAD["path"], "act")
    T.allow(platform)  # the first schedule's own two presses
    assert store.get(T.NOTEPAD["path"])["unattended"] is True
    assert _live(platform, T.SCHEDULE) and _live(platform, OTHER) == []
    _fresh(desk)
    status, words, _row = T.fire(platform, OTHER)
    assert status == BR.NEEDS_YOU and words == DR.CONSENT_NEEDED.format(name=OTHER), (status, words)
    assert desk.acts == []
    _fresh(desk)
    status, words, _row = T.fire(platform)
    assert status == BR.DONE, (status, words)


def test_a_yes_kept_from_before_is_taken_back_by_the_next_allow(platform, desk, tmp_path):
    """An install from before H-33 kept every schedule's yes when the
    program was turned off. The next Allow (on another schedule) takes those
    back before it turns the program on again."""
    _two_schedules(platform, tmp_path)
    store = platform.desktop_programs
    hook, store.on_taken_back = store.on_taken_back, None
    try:
        store.unattended_off(T.NOTEPAD["path"])  # as before H-33: the flag only
    finally:
        store.on_taken_back = hook
    assert _live(platform, OTHER), "the old yes was kept (the install before H-33)"
    T.allow(platform)
    assert _live(platform, T.SCHEDULE) and _live(platform, OTHER) == []
    _fresh(desk)
    status, _words, _row = T.fire(platform, OTHER)
    assert status == BR.NEEDS_YOU and desk.acts == []


def test_settings_turn_off_through_its_route_takes_back_every_schedules_yes(tmp_path, monkeypatch):
    """The press itself: ``PATCH /desktop/programs {unattended: false}``."""
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-bearer-h33")
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    T.install(monkeypatch, T.FakeDesk())
    T.allow_acting(p)
    try:
        _two_schedules(p, tmp_path)
        c = TestClient(app)
        off = c.patch("/desktop/programs", json={"path": T.NOTEPAD["path"], "unattended": False},
                      headers={"Authorization": "Bearer test-bearer-h33"})
        assert off.status_code == 200, off.text
        assert _live(p, T.SCHEDULE) == [] and _live(p, OTHER) == []
        state = c.get(f"/desktop/replays/{OTHER}", headers={"Authorization": "Bearer test-bearer-h33"}).json()
        assert state["allowed"] is False
    finally:
        with DR._LIVE_LOCK:
            DR._LIVE.clear()
        REC._reset_for_tests()


def test_a_program_another_task_does_not_use_keeps_its_schedules_yes(platform, desk, tmp_path):
    """Only the schedules whose task works in the program turned off lose
    their yes (control: not every yes in the app)."""
    _two_schedules(platform, tmp_path)
    taken = DR.take_back(platform, [r"C:\Programs\Other\other.exe"])
    assert taken == 0 and _live(platform, T.SCHEDULE) and _live(platform, OTHER)


# --------------------------------------------------------------------------- #
# B2: a box whose text could not be read is never typed over
# --------------------------------------------------------------------------- #


def _doc(desk) -> dict:
    return next(n for n in desk.nodes if n["name"] == "Text editor")


def test_a_box_whose_text_could_not_be_read_is_never_typed_over(platform, desk, tmp_path):
    T.save_default(platform, tmp_path)
    T.add_schedule(platform)
    T.allow(platform)
    _fresh(desk)
    doc = _doc(desk)
    doc.pop("value", None)
    doc["unread"] = True
    status, words, row = T.fire(platform)
    assert status == BR.NEEDS_YOU and row["steps_done"] == 0, (status, words)
    assert desk.acts == []
    assert words.startswith(DR.BOX_UNREAD.format(
        n=1, said="type in the document “Text editor” in Notepad", name="Notepad", seen="“Untitled - Notepad”",
    )), words
    ready = asyncio.run(DR.precheck(platform, T.TASK))
    assert ready == {"ok": False, "words": DR.PRECHECK_UNREAD.format(
        who="Notepad", seen="“Untitled - Notepad”", role="document", name="Text editor")}, ready
    # Control: the same box read as empty is typed in.
    doc.pop("unread")
    _fresh(desk)
    status, words, _row = T.fire(platform)
    assert status == BR.DONE, (status, words)


class _El:
    CurrentName = "Text editor"
    CurrentProcessId = 100
    CurrentControlType = 50030  # document
    CurrentAutomationId = "15"
    CurrentIsPassword = False
    CurrentIsEnabled = True
    CurrentClassName = ""

    def __init__(self, fail: bool, pattern_fails: "bool | None" = None) -> None:
        self.fail = fail
        self.pattern_fails = fail if pattern_fails is None else pattern_fails

    def GetCurrentPropertyValue(self, _pid: Any) -> str:  # noqa: N802 — UI Automation's name
        if self.fail:
            raise OSError("the element did not answer")
        return ""

    def GetCurrentPattern(self, _pid: Any) -> Any:  # noqa: N802
        if self.pattern_fails:
            raise OSError("the element did not answer")
        return None

    def GetRuntimeId(self) -> list[int]:  # noqa: N802
        return [7]


class _UIA:
    UIA_ValueValuePropertyId = 1
    UIA_TextPatternId = 2


def test_the_reading_child_never_reads_a_failed_read_as_an_empty_box():
    """The child marks a box it could not read ``unread`` (and gives no
    value); an empty box it read gives "" (control). The look's words say so."""
    assert W._value_of(_El(fail=True), _UIA, "document") is None
    # Its value read failed and it has no text to read another way.
    assert W._value_of(_El(fail=True, pattern_fails=False), _UIA, "document") is None
    assert W._value_of(_El(fail=True), _UIA, "button") is None
    assert W._value_of(_El(fail=False), _UIA, "document") == ""
    assert W._value_of(_El(fail=False), _UIA, "button") == ""
    text = render("Notepad", {"window": {"title": "Untitled - Notepad"}, "nodes": [
        {"depth": 0, "role": "document", "name": "Text editor", "unread": True},
    ]})
    assert "[document] Text editor (its text could not be read)" in text, text


# --------------------------------------------------------------------------- #
# B3: the words for a box holding other text
# --------------------------------------------------------------------------- #


def test_the_box_words_name_the_window_say_it_may_be_another_file_and_never_say_empty_it():
    for words in (DR.BOX_HOLDS, DR.PRECHECK_BOX):
        said = words.format(n=1, said="type", name="Notepad", who="Notepad", seen="“notes.txt - Notepad”",
                            role="document")
        assert "Notepad's window “notes.txt - Notepad”" in said, said
        assert "may be showing another file of the same name" in said, said
        assert "leave its text as it is" in said, said
        for advice in ("leave it empty", "Leave it empty", "empty it", "delete", "clear"):
            assert advice not in said, (advice, said)


# --------------------------------------------------------------------------- #
# B4: a check that passes whatever the task did is refused at the save
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("check, why", [
    ({"kind": "text_present", "value": "note for the team"}, REC.HOLLOW_TYPED),
    ({"kind": "title_contains", "value": "Notepad"}, REC.HOLLOW_TITLE),
    ({"kind": "title_contains", "value": "untitled"}, REC.HOLLOW_TITLE),
    ({"kind": "text_present", "value": "Untitled - Notepad"}, REC.HOLLOW_TITLE),
])
def test_a_check_the_tasks_own_typing_or_the_windows_title_satisfies_is_refused(platform, desk, tmp_path,
                                                                                  check, why):
    with pytest.raises(REC.TaskRefused) as err:
        T.save_default(platform, tmp_path, checks=[{"kind": "element_present", "value": "Word wrap"}, check])
    assert str(err.value) == REC.HOLLOW_CHECK.format(i=2, what=DR.check_words(check), why=why), str(err.value)
    assert not REC.task_dir(platform.config.home, T.TASK).exists()


def test_the_save_tool_says_the_refusal_in_plain_words(platform, desk, tmp_path):
    """Through ``desktop_save_task`` as a chat calls it."""
    from ._fakes.desktop_host import Answers
    from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

    folder = tmp_path / "work"
    folder.mkdir()
    turn = open_chat_turn(Answers(), "turn-h33-hollow")
    try:
        ctx = T.chat_ctx(platform, folder, turn, thread="thread-h33-hollow")
        T.note_steps(ctx, ("set_value", "Text editor", {}))
        saved = asyncio.run(platform.registry.invoke(
            "desktop_save_task",
            {"name": T.TASK, "checks": [{"kind": "title_contains", "value": "Notepad"}],
             "always_type": {"1": T.ALWAYS}},
            ctx, platform.permissions, session_allow=["desktop_save_task"],
        ))
    finally:
        close_chat_turn(turn)
    assert not saved.ok
    assert "would pass whatever the task did" in (saved.error or ""), saved.error
    assert "Nothing was saved." in (saved.error or "")


def test_a_check_only_the_result_can_pass_is_kept(platform, desk, tmp_path):
    """Control: the run's own mark on the title ("*", changes not saved) and
    words the task does not type are kept."""
    saved = T.save_default(platform, tmp_path, checks=[
        {"kind": "title_contains", "value": "*"},
        {"kind": "text_present", "value": "Saved to the team folder"},
    ])
    doc = json.loads(saved.path.read_text(encoding="utf-8"))
    assert [c["value"] for c in doc["checks"]] == ["*", "Saved to the team folder"]


# --------------------------------------------------------------------------- #
# B5: a program of the same name in another place is never vouched for
# --------------------------------------------------------------------------- #


def test_a_program_of_the_same_name_elsewhere_is_never_called_the_same_program():
    said = DR.MOVED.format(name="Notepad", what="the task cannot run in it")
    assert "a program of the same name is open from another place" in said, said
    assert "unless you let it again" in said, said
    for vouch in ("update", "moved", "the same program", "is open, but from another place"):
        assert vouch not in said, (vouch, said)


# --------------------------------------------------------------------------- #
# B6: Emergency stop, on when the tool starts, wins before anything is read
# --------------------------------------------------------------------------- #


def test_emergency_stop_on_at_the_tools_start_refuses_in_its_own_words(platform, desk, tmp_path):
    """On before the run (a schedule's own check missed it, or the task was
    started some other way): the tool refuses in its own words, before the
    task is read, and nothing in Notepad is read or done. (Without that
    check the run's own stop before step 1 says "was turned on" instead.)"""
    T.save_default(platform, tmp_path)
    T.add_schedule(platform)
    T.allow(platform)
    _fresh(desk)
    platform.config.autonomy_kill_switch = True
    try:
        status, words, row = T.fire(platform)
    finally:
        platform.config.autonomy_kill_switch = False
    assert status == BR.CANCELLED, (status, words)
    assert words == "Emergency stop is on, so the recorded task did not run. Nothing was done.", words
    assert desk.asks == [] and desk.acts == [] and row["steps_done"] == 0
