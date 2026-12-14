"""Next leaps 35-c: a saved desktop task runs with nobody there only with BOTH
yeses, every run (D-35.3: "Only in programs you marked for it, only recorded
tasks, and anything risky still stops and waits").

* No yes at all: it asks (Needs you), and no window is read or touched.
* Each program "may run with nobody there" but no standing OK for the
  schedule: the REAL registry refuses (its ask has nobody to answer it).
* The standing OK but a program without its yes: refused by name, nothing
  read. Switching the program, or adding it to the never list, takes the
  yes back.
* An edited ``steps.json`` (a new hash): the old OK covers nothing.
* The yes names every program; each must already let Jarvis act in it; one
  transaction, and a failure leaves nothing behind.
* Settings can turn "may run with nobody there" off, never on.
* A run never asks about a program; only a run this module started gets
  through the reading and acting doors.
* A Deny on the task's tool or on a step's tool is never lifted.
* Asked for in chat, the schedule goes through the same checks, and its first
  run still asks for Allow.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from iron_jarvis.browser import replay as BR
from iron_jarvis.core.grants import args_hash
from iron_jarvis.desktop import recording as REC
from iron_jarvis.desktop import replay as DR
from iron_jarvis.scheduling.checks import ScheduleRefused, check_payload
from iron_jarvis.tools.base import ToolContext

from ._fakes import desktop_task as T
from ._fakes.desktop_host import stop_control


@pytest.fixture
def desk(platform, monkeypatch):
    desk = T.install(monkeypatch, T.FakeDesk())
    stop_control(platform.event_bus)
    T.allow_acting(platform)
    yield desk
    with DR._LIVE_LOCK:
        DR._LIVE.clear()
    REC._reset_for_tests()


def _grants(platform):
    return [g for g in platform.grants.list("schedule") if g.scope_id == T.SCHEDULE]


def _row(platform):
    return platform.desktop_programs.get(T.NOTEPAD["path"])


def _ready(platform, tmp_path, *, allow: bool = True):
    T.save_default(platform, tmp_path)
    T.add_schedule(platform)
    if allow:
        T.allow(platform)


def test_with_no_yes_it_asks_and_touches_nothing(platform, desk, tmp_path):
    _ready(platform, tmp_path, allow=False)
    status, words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and words == DR.CONSENT_NEEDED.format(name=T.SCHEDULE)
    assert desk.asks == [] and desk.acts == []


def test_the_programs_yes_alone_is_not_enough_the_registry_refuses(platform, desk, tmp_path):
    _ready(platform, tmp_path, allow=False)
    platform.desktop_programs.mark_unattended({T.NOTEPAD["path"]: T.NOTEPAD["publisher"]})
    assert _row(platform)["unattended"] is True
    status, words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and words == DR.CONSENT_NEEDED.format(name=T.SCHEDULE)
    assert desk.asks == [] and desk.acts == []


def test_the_standing_ok_without_the_programs_yes_is_refused_by_name(platform, desk, tmp_path):
    _ready(platform, tmp_path)
    # H-33: Turn off takes the schedule's yes back with it now; a yes still
    # live with the program's own yes gone is an install from before H-33
    # (the flag only), so the tool's own check by name is what refuses it.
    store = platform.desktop_programs
    hook, store.on_taken_back = store.on_taken_back, None
    try:
        store.unattended_off(T.NOTEPAD["path"])
    finally:
        store.on_taken_back = hook
    assert _grants(platform), "the schedule's yes from before H-33 is still live"
    status, words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and words == DR.NOBODY_THERE.format(name="Notepad")
    assert desk.asks == [] and desk.acts == []


@pytest.mark.parametrize("how", ["read", "off", "never"])
def test_switching_the_program_or_the_never_list_takes_the_yes_back(platform, desk, tmp_path, how):
    _ready(platform, tmp_path)
    assert _row(platform)["unattended"] is True
    if how == "never":
        platform.desktop_programs.never_add("notepad.exe")
    else:
        platform.desktop_programs.switch(T.NOTEPAD["path"], how)
    assert _row(platform)["unattended"] is False
    if how == "read":
        # Read and act again: the old yes does not come back by itself.
        platform.desktop_programs.switch(T.NOTEPAD["path"], "act")
        assert _row(platform)["unattended"] is False
    status, _words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU
    assert desk.acts == []


def test_an_edited_task_asks_again(platform, desk, tmp_path):
    _ready(platform, tmp_path)
    task = REC.load_task(platform.config.home, T.TASK)
    doc = json.loads(task.path.read_text(encoding="utf-8"))
    doc["steps"][0]["text"] = "Another note for the team"
    task.path.write_text(json.dumps(doc), encoding="utf-8")
    status, words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and words == DR.CONSENT_NEEDED.format(name=T.SCHEDULE)
    assert desk.acts == []
    # Allowed again, it runs: the OK names the new hash, and the old one goes.
    T.allow(platform)
    assert len(_grants(platform)) == 1
    status, words, _row_ = T.fire(platform)
    assert status == BR.DONE, words
    assert desk.acted("set_value")[0]["value"] == "Another note for the team"


def test_the_standing_ok_is_for_the_exact_name_and_hash(platform, desk, tmp_path):
    _ready(platform, tmp_path)
    task = REC.load_task(platform.config.home, T.TASK)
    held = _grants(platform)
    assert len(held) == 1 and held[0].tool == DR.REPLAY_TOOL
    assert held[0].label == f"Run the recorded task “{T.TASK}” in Notepad with nobody there"
    assert held[0].args_hash == args_hash(DR.REPLAY_TOOL, {"task": T.TASK, "steps": task.sha})
    assert round((held[0].expires_at - held[0].created_at).total_seconds() / 86400) == 30
    state = DR.consent_state(platform, T.SCHEDULE)
    assert state["allowed"] is True and state["programs"] == [
        {"path": T.NOTEPAD["path"].lower(), "name": "Notepad", "may_act": True, "allowed": True},
    ]


def test_the_yes_must_name_every_program(platform, desk, tmp_path):
    _ready(platform, tmp_path, allow=False)
    shown = DR.consent_state(platform, T.SCHEDULE)["steps_hash"]
    for named in ([], [r"C:\Programs\Other\other.exe"], [T.NOTEPAD["path"], r"C:\Programs\Other\other.exe"]):
        with pytest.raises(DR.ReplayRefused):
            DR.allow_schedule(platform, T.SCHEDULE, named, shown)
    assert _grants(platform) == [] and _row(platform)["unattended"] is False
    assert DR.consent_state(platform, T.SCHEDULE)["allowed"] is False


@pytest.mark.parametrize("how", ["read", "never", "publisher"])
def test_a_program_jarvis_may_not_act_in_cannot_be_allowed_and_nothing_is_left(platform, desk, tmp_path, how):
    _ready(platform, tmp_path, allow=False)
    if how == "read":
        platform.desktop_programs.switch(T.NOTEPAD["path"], "read")
    elif how == "never":
        platform.desktop_programs.never_add("Notepad")
    else:
        task = REC.load_task(platform.config.home, T.TASK)
        doc = json.loads(task.path.read_text(encoding="utf-8"))
        for step in doc["steps"]:
            step["program"]["publisher"] = "Someone Else"
        task.path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(DR.ReplayRefused) as err:
        T.allow(platform)
    assert "Nothing was changed" in str(err.value)
    # The standing OK made first was taken back; no program row changed.
    assert _grants(platform) == []
    assert _row(platform)["unattended"] is False


def test_a_program_the_fixed_never_list_names_cannot_be_allowed(platform, desk, tmp_path, monkeypatch):
    """A program whose own answer is still Read and act but that the FIXED
    never list now names (a class added by a later update): Allow is refused
    in the never list's words by the check inside the one transaction
    (``DesktopPrograms.mark_unattended``), and nothing is left behind."""
    from iron_jarvis.desktop import never as N

    _ready(platform, tmp_path, allow=False)
    assert _row(platform)["access"] == "act"
    monkeypatch.setitem(N._EXES, "passwords", N._EXES["passwords"] | {"notepad.exe"})
    with pytest.raises(DR.ReplayRefused) as err:
        T.allow(platform)
    assert str(err.value) == (
        "Notepad is on the list of programs Jarvis never touches, so it cannot run there. Nothing was changed."
    )
    assert _grants(platform) == []
    assert _row(platform)["unattended"] is False and _row(platform)["access"] == "act"


def test_the_rows_state_says_each_step_with_the_text_it_types(platform, desk, tmp_path):
    """Before Allow the row reads every step from steps.json, a typing step
    with the text it types every time (``GET /desktop/replays/{schedule}``)."""
    _ready(platform, tmp_path, allow=False)
    state = DR.consent_state(platform, T.SCHEDULE)
    assert state["steps"] == [
        {"n": 1, "kind": "type", "words": f"type “{T.ALWAYS}” in the document “Text editor” in Notepad"},
        {"n": 2, "kind": "press", "words": "press the menu item “Word wrap” in Notepad"},
    ]


def test_settings_turns_nobody_there_off_never_on(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-bearer-35c")
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    T.install(monkeypatch, T.FakeDesk())
    T.allow_acting(p)
    p.desktop_programs.mark_unattended({T.NOTEPAD["path"]: T.NOTEPAD["publisher"]})
    h = {"Authorization": "Bearer test-bearer-35c"}
    c = TestClient(app)
    p.desktop_programs.unattended_off(T.NOTEPAD["path"])
    for body in ({"path": T.NOTEPAD["path"], "unattended": True},
                 {"path": T.NOTEPAD["path"], "access": "act", "unattended": True}):
        on = c.patch("/desktop/programs", json=body, headers=h)
        assert on.status_code == 400 and "never here" in on.json()["detail"]
        assert p.desktop_programs.get(T.NOTEPAD["path"])["unattended"] is False
    p.desktop_programs.mark_unattended({T.NOTEPAD["path"]: T.NOTEPAD["publisher"]})
    off = c.patch("/desktop/programs", json={"path": T.NOTEPAD["path"], "unattended": False}, headers=h)
    assert off.status_code == 200 and off.json()["program"]["unattended"] is False
    assert off.json()["program"]["access"] == "act"
    missing = c.patch("/desktop/programs", json={"path": r"C:\Programs\Other\other.exe", "unattended": False},
                      headers=h)
    assert missing.status_code == 404
    # The yes itself is the schedule's row's (its route), naming each program.
    T.save_default(p, tmp_path)
    T.add_schedule(p)
    shown = c.get(f"/desktop/replays/{T.SCHEDULE}", headers=h).json()["steps_hash"]
    wrong = c.post(f"/desktop/replays/{T.SCHEDULE}/allow", json={"programs": [], "steps_hash": shown}, headers=h)
    assert wrong.status_code == 409
    right = c.post(f"/desktop/replays/{T.SCHEDULE}/allow",
                   json={"programs": [T.NOTEPAD["path"]], "steps_hash": shown}, headers=h)
    assert right.status_code == 200, right.text
    state = c.get(f"/desktop/replays/{T.SCHEDULE}", headers=h).json()
    assert state["allowed"] is True and state["programs"][0]["name"] == "Notepad"


def test_a_run_never_asks_about_a_program(platform, desk, tmp_path):
    """The program's own answer is read under its lock, and with nobody
    there it is never asked: a program Jarvis may only read stops the run
    before anything is read, and its row is unchanged."""
    _ready(platform, tmp_path)
    platform.desktop_programs.switch(T.NOTEPAD["path"], "read")
    before = _row(platform)
    # The schedule's OK is still live; only the program's answer is missing.
    task = REC.load_task(platform.config.home, T.TASK)
    platform.grants.create("schedule", T.SCHEDULE, DR.REPLAY_TOOL,
                           args_hash(DR.REPLAY_TOOL, DR.replay_args(task.name, task.sha)), "x")
    status, words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and "may not run with nobody there" in words
    assert desk.acts == [] and "look" not in desk.ops()
    assert _row(platform) == before


def test_the_look_and_act_doors_refuse_a_run_they_did_not_see_start(platform, desk, tmp_path):
    _ready(platform, tmp_path)
    task = REC.load_task(platform.config.home, T.TASK)

    def ctx(session: str, turn: str, *, cannot_ask: bool = True) -> ToolContext:
        return ToolContext(workspace=tmp_path, session_id=session, agent_run_id="r", turn_id=turn,
                           cannot_ask=cannot_ask, config=platform.config, event_bus=platform.event_bus,
                           engine=platform.engine)

    async def tries() -> list:
        out = []
        for c in (ctx("chat", "t1"), ctx(DR.SESSION_PREFIX + "made-up", DR.TURN_PREFIX + "made-up"),
                  ctx("mcp:outside", "t2")):
            out.append(await platform.registry.invoke(
                DR.REPLAY_TOOL, DR.replay_args(task.name, task.sha), c, platform.permissions,
                session_allow=[DR.REPLAY_TOOL],
            ))
            out.append(await platform.registry.get("desktop_look").execute({"program": "Notepad"}, c))
        return out

    results = asyncio.run(tries())
    assert all(not r.ok for r in results)
    assert results[0].error.startswith(DR.NOT_FROM_HERE) and results[2].error.startswith(DR.NOT_FROM_HERE)
    assert desk.asks == [] and desk.acts == []
    # A registered run's session, but another turn: still refused.
    live = DR._Live(platform.config, DR.TURN_PREFIX + "real", unattended=True)
    DR._register(DR.SESSION_PREFIX + "real", live)
    try:
        wrong_turn = asyncio.run(platform.registry.get("desktop_look").execute(
            {"program": "Notepad"}, ctx(DR.SESSION_PREFIX + "real", "some-other-turn")))
        could_ask = asyncio.run(platform.registry.get("desktop_look").execute(
            {"program": "Notepad"}, ctx(DR.SESSION_PREFIX + "real", DR.TURN_PREFIX + "real", cannot_ask=False)))
    finally:
        DR._unregister(DR.SESSION_PREFIX + "real")
    assert not wrong_turn.ok and not could_ask.ok
    assert desk.asks == []


def test_a_deny_on_the_task_or_a_step_is_never_lifted(platform, desk, tmp_path):
    _ready(platform, tmp_path)
    platform.config.permissions[DR.REPLAY_TOOL] = "deny"
    platform.permissions._base[DR.REPLAY_TOOL] = "deny"  # as settings/writer sets it
    status, words, _row_ = T.fire(platform)
    assert status == BR.FAILED and words == DR.DENIED.format(name=T.TASK)
    platform.permissions._base[DR.REPLAY_TOOL] = "allow"
    platform.config.permissions[DR.REPLAY_TOOL] = "allow"
    platform.permissions._base["desktop_type"] = "deny"
    status, words, _row_ = T.fire(platform)
    assert status == BR.FAILED and words == DR.STEP_DENIED.format(what="Typing", name=T.TASK)
    assert desk.asks == [] and desk.acts == []
    # An Allow on the task's tool is lowered to ask: only the standing OK lifts it.
    platform.permissions._base["desktop_type"] = "ask"
    for g in _grants(platform):
        platform.grants.revoke(g.id)
    status, words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and words == DR.CONSENT_NEEDED.format(name=T.SCHEDULE)
    assert desk.acts == []


def test_the_schedule_knob_is_checked(platform, desk, tmp_path, monkeypatch):
    from iron_jarvis.desktop import client as desktop_client

    T.save_default(platform, tmp_path)
    for payload, words in (
        ({"task": "x", "desktop": T.TASK, "browser": "jarvis"}, "not both"),
        ({"task": "x", "desktop": "No such task"}, "no recorded task called"),
        ({"task": "x", "desktop": ""}, "must name the recorded task"),
    ):
        with pytest.raises(ScheduleRefused) as err:
            check_payload(platform, "s2", "task", payload)
        assert words in err.value.detail, err.value.detail
    check_payload(platform, "s3", "task", {"task": "x", "desktop": T.TASK})
    monkeypatch.setattr(desktop_client, "available", lambda: False)
    with pytest.raises(ScheduleRefused) as err:
        check_payload(platform, "s4", "task", {"task": "x", "desktop": T.TASK})
    assert "only on Windows" in err.value.detail


def test_a_schedule_asked_for_in_chat_still_asks_on_its_first_run(platform, desk, tmp_path):
    T.save_default(platform, tmp_path)
    ctx = ToolContext(workspace=tmp_path, session_id="chat-1", agent_run_id="r", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    made = asyncio.run(platform.registry.invoke(
        "schedule_create",
        {"name": "from-chat", "cron": "0 7 * * 1", "task": "Run my weekly note", "payload": {"desktop": T.TASK}},
        ctx, platform.permissions, session_allow=["schedule_create"],
    ))
    assert made.ok, made.error
    status, words, _row_ = T.fire(platform, "from-chat")
    assert status == BR.NEEDS_YOU and words == DR.CONSENT_NEEDED.format(name="from-chat")
    assert desk.acts == []


def test_the_phone_cannot_give_the_yes_or_read_a_window():
    from iron_jarvis.phone.allowed import refusal_for

    assert refusal_for("POST", "/desktop/replays/{schedule}/allow") is not None
    assert refusal_for("POST", "/desktop/precheck") is not None
    assert refusal_for("GET", "/desktop/replays/{schedule}") is None


def test_saving_is_only_from_the_chat_on_this_pc(platform, desk, tmp_path):
    ctx = T.chat_ctx(platform, tmp_path, "turn-35c-away")
    T.note_steps(ctx, ("press", "Word wrap", {}))
    away = asyncio.run(platform.registry.get("desktop_save_task").execute(
        {"name": "Away", "checks": T.CHECKS}, ctx))
    assert not away.ok and away.error == REC.NOT_HERE
    assert REC.has_steps(REC.chat_key(ctx))


def test_the_chat_offers_saving_only_after_jarvis_acted_in_a_program_in_it(tmp_path, monkeypatch):
    """Both chat lanes' shared arming (``chat_turn._resolve_armed_tools``):
    ``desktop_save_task`` is offered in a chat that did something in a
    program's window (the recorder holds its steps), never in another one."""
    from types import SimpleNamespace

    from iron_jarvis.daemon import chat_turn as CT
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.desktop import client as desktop_client

    d = SimpleNamespace(platform=create_app(str(tmp_path / "home")).state.platform)
    monkeypatch.setattr(desktop_client, "available", lambda: True)
    REC._reset_for_tests()

    def armed(thread: str) -> list[str]:
        body = ChatBody(messages=[{"role": "user", "content": "save that as Weekly note and run it every Monday"}],
                        auto_tools=True, thread_id=thread)
        return list(CT._resolve_armed_tools(d, body)[0])

    assert "desktop_save_task" not in armed("thread-a")
    ctx = T.chat_ctx(d.platform, tmp_path, "turn-a", thread="thread-a")
    T.note_steps(ctx, ("press", "Word wrap", {}))
    assert "desktop_save_task" in armed("thread-a")
    assert "desktop_save_task" not in armed("thread-b")
    monkeypatch.setattr(desktop_client, "available", lambda: False)
    assert "desktop_save_task" not in armed("thread-a")
    REC._reset_for_tests()


# --------------------------------------------------------------------------- #
# Review 2: Allow is for the version of the task the row showed.
# --------------------------------------------------------------------------- #


#: The text a replaced task types: a check of the task still passes on it.
NEVER_READ = "A note for the team that nobody read"


def _replace_text(platform, text: str) -> None:
    """``steps.json`` replaced (a chat's save with replace, or a hand edit):
    the typing step now types ``text``."""
    task = REC.load_task(platform.config.home, T.TASK)
    doc = json.loads(task.path.read_text(encoding="utf-8"))
    doc["steps"][0]["text"] = text
    task.path.write_text(json.dumps(doc), encoding="utf-8")


def test_allow_is_kept_only_for_the_version_the_row_showed(platform, desk, tmp_path):
    """The row read text A; the task was replaced with text B before Allow:
    the yes is refused, nothing is kept, and the task never types B unread."""
    _ready(platform, tmp_path, allow=False)
    shown = DR.consent_state(platform, T.SCHEDULE)
    assert shown["steps"][0]["words"].startswith(f"type “{T.ALWAYS}”")
    _replace_text(platform, NEVER_READ)
    with pytest.raises(DR.ReplayRefused) as err:
        DR.allow_schedule(platform, T.SCHEDULE, [T.NOTEPAD["path"]], shown["steps_hash"])
    assert str(err.value) == DR.CHANGED_SINCE_SHOWN
    assert _grants(platform) == [] and _row(platform)["unattended"] is False
    # No version at all is refused the same way.
    for none in ("", "   "):
        with pytest.raises(DR.ReplayRefused):
            DR.allow_schedule(platform, T.SCHEDULE, [T.NOTEPAD["path"]], none)
    assert _grants(platform) == [] and _row(platform)["unattended"] is False
    status, _words, _row_ = T.fire(platform)
    assert status == BR.NEEDS_YOU and desk.acts == []
    # Read again, the row shows B and its version; that Allow is kept, and the
    # run types what the row showed.
    again = DR.consent_state(platform, T.SCHEDULE)
    assert again["steps_hash"] != shown["steps_hash"]
    assert again["steps"][0]["words"].startswith(f"type “{NEVER_READ}”")
    DR.allow_schedule(platform, T.SCHEDULE, [T.NOTEPAD["path"]], again["steps_hash"])
    status, words, _row_ = T.fire(platform)
    assert status == BR.DONE, words
    assert desk.acted("set_value")[0]["value"] == NEVER_READ


def test_the_allow_route_refuses_a_version_the_row_did_not_show(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-bearer-35c")
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    T.install(monkeypatch, T.FakeDesk())
    T.allow_acting(p)
    T.save_default(p, tmp_path)
    T.add_schedule(p)
    h = {"Authorization": "Bearer test-bearer-35c"}
    c = TestClient(app)
    shown = c.get(f"/desktop/replays/{T.SCHEDULE}", headers=h).json()
    _replace_text(p, NEVER_READ)
    for body in ({"programs": [T.NOTEPAD["path"]], "steps_hash": shown["steps_hash"]},
                 {"programs": [T.NOTEPAD["path"]]}):
        out = c.post(f"/desktop/replays/{T.SCHEDULE}/allow", json=body, headers=h)
        assert out.status_code == 409 and out.json()["detail"] == DR.CHANGED_SINCE_SHOWN
    assert [g for g in p.grants.list("schedule") if g.scope_id == T.SCHEDULE] == []
    assert p.desktop_programs.get(T.NOTEPAD["path"])["unattended"] is False
    again = c.get(f"/desktop/replays/{T.SCHEDULE}", headers=h).json()
    ok = c.post(f"/desktop/replays/{T.SCHEDULE}/allow",
                json={"programs": [T.NOTEPAD["path"]], "steps_hash": again["steps_hash"]}, headers=h)
    assert ok.status_code == 200, ok.text


# --------------------------------------------------------------------------- #
# Review 4: a NEW chat's first reply. The page sends it before its first save
# names the chat (no thread_id), then links it (POST /chat/turns/{id}/thread);
# what Jarvis did in that reply is the chat's, so the next message saves it.
# --------------------------------------------------------------------------- #

NEW_THREAD = "thread-35c-new"
SAVE_WORDS = "Save what you just did as Weekly note and run it every Monday"


def _new_chat(tmp_path, monkeypatch):
    """A scratch daemon app (own home, no port, no keys), the fake desk, and
    a client for the real link route."""
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-bearer-35c-new")
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    desk = T.install(monkeypatch, T.FakeDesk())
    stop_control(p.event_bus)
    T.allow_acting(p)
    folder = tmp_path / "work"
    folder.mkdir()
    client = TestClient(app)

    def link(turn: str) -> None:
        out = client.post(f"/chat/turns/{turn}/thread", json={"thread_id": NEW_THREAD},
                          headers={"Authorization": "Bearer test-bearer-35c-new"})
        assert out.status_code == 200, out.text

    return p, desk, folder, link


def _armed_for_next_message(p) -> list[str]:
    """Both chat lanes' shared arming for the chat's next message, which
    carries the chat's id."""
    from types import SimpleNamespace

    from iron_jarvis.daemon import chat_turn as CT
    from iron_jarvis.daemon.schemas import ChatBody

    body = ChatBody(messages=[{"role": "user", "content": SAVE_WORDS}], auto_tools=True,
                    thread_id=NEW_THREAD, turn_id="turn-35c-new-2")
    return list(CT._resolve_armed_tools(SimpleNamespace(platform=p), body)[0])


def _first_reply_presses_word_wrap(p, folder) -> None:
    from ._fakes.desktop_host import Answers
    from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

    turn = open_chat_turn(Answers(), "turn-35c-new-1")
    try:
        ctx = T.chat_ctx(p, folder, turn, thread="")

        async def act() -> None:
            look = await p.registry.invoke("desktop_look", {"program": "Notepad"}, ctx, p.permissions,
                                           session_allow=["desktop_look"])
            assert look.ok, look.error
            pressed = await p.registry.invoke("desktop_press", {"program": "Notepad", "control": "7.1.5"}, ctx,
                                              p.permissions, session_allow=["desktop_press"])
            assert pressed.ok, pressed.error

        asyncio.run(act())
    finally:
        close_chat_turn(turn)


def _next_message_saves(p, folder) -> object:
    from ._fakes.desktop_host import Answers
    from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

    turn = open_chat_turn(Answers(), "turn-35c-new-2")
    try:
        ctx = T.chat_ctx(p, folder, turn, thread=NEW_THREAD)
        return asyncio.run(p.registry.invoke("desktop_save_task", {"name": T.TASK, "checks": T.CHECKS}, ctx,
                                             p.permissions, session_allow=["desktop_save_task"]))
    finally:
        close_chat_turn(turn)


def test_a_new_chats_first_reply_is_saved_from_its_next_message(tmp_path, monkeypatch):
    """THE HANDBOOK'S OWN EXAMPLE in a new chat: the first reply acts in
    Notepad with no chat id yet, the page links it, and the next message
    (with the chat's id) is offered the save and keeps that step."""
    p, desk, folder, link = _new_chat(tmp_path, monkeypatch)
    try:
        _first_reply_presses_word_wrap(p, folder)
        assert [r["action"] for r in desk.acts] == ["press"]
        link("turn-35c-new-1")
        assert "desktop_save_task" in _armed_for_next_message(p)
        saved = _next_message_saves(p, folder)
        assert saved.ok, saved.error
        assert saved.data["steps"] == 1 and "press the menu item “Word wrap” in Notepad" in saved.output
        # The steps it took are cleared, under either key.
        assert REC.noted(f"t:{NEW_THREAD}") == [] and REC.noted("r:turn-35c-new-1") == []
    finally:
        REC._reset_for_tests()


def test_a_link_that_lands_before_the_first_reply_acts_makes_its_steps_the_chats(tmp_path, monkeypatch):
    """The page's save can land, and the link with it, before the first
    reply's first step: every step that reply notes is the chat's."""
    p, _desk, folder, link = _new_chat(tmp_path, monkeypatch)
    try:
        link("turn-35c-new-1")
        _first_reply_presses_word_wrap(p, folder)
        assert "desktop_save_task" in _armed_for_next_message(p)
        saved = _next_message_saves(p, folder)
        assert saved.ok, saved.error
        assert saved.data["steps"] == 1
    finally:
        REC._reset_for_tests()


def test_with_no_link_the_refusal_says_what_jarvis_holds_not_what_was_done(tmp_path, monkeypatch):
    """A first reply the page never linked: its steps are not this chat's,
    so the next message is not offered the save, and the refusal says what
    Jarvis holds for the chat, never that Jarvis did nothing in it."""
    p, _desk, folder, _link = _new_chat(tmp_path, monkeypatch)
    try:
        _first_reply_presses_word_wrap(p, folder)
        assert "desktop_save_task" not in _armed_for_next_message(p)
        saved = _next_message_saves(p, folder)
        assert not saved.ok and (saved.error or "").startswith(REC.NOTHING), saved.error
        assert "holds no steps" in REC.NOTHING and "has not done" not in REC.NOTHING
        assert "Nothing was saved." in REC.NOTHING
    finally:
        REC._reset_for_tests()


def test_a_linked_replys_steps_come_first_stay_bounded_and_its_first_link_stands(platform, tmp_path):
    REC._reset_for_tests()
    try:
        first = T.chat_ctx(platform, tmp_path, "turn-35c-order", thread="")
        later = T.chat_ctx(platform, tmp_path, "turn-35c-order-2", thread=NEW_THREAD)
        T.note_steps(first, ("press", "Word wrap", {}))
        T.note_steps(later, ("press", "Delete", {}))
        REC.link_turn("turn-35c-order", NEW_THREAD)
        assert [s["control"]["name"] for s in REC.noted(f"t:{NEW_THREAD}")] == ["Word wrap", "Delete"]
        assert REC.noted("r:turn-35c-order") == REC.noted(f"t:{NEW_THREAD}")
        # A second link of the same reply to another chat moves nothing.
        REC.link_turn("turn-35c-order", "thread-35c-other")
        T.note_steps(first, ("press", "Word wrap", {}))
        assert REC.noted("t:thread-35c-other") == []
        assert len(REC.noted(f"t:{NEW_THREAD}")) == 3
        # The linked reply itself saves the chat's steps, and that clears
        # them for the chat.
        saved = REC.save_task(platform.config.home, REC.chat_key(first), first, name=T.TASK, checks=T.CHECKS)
        assert len(saved.steps) == 3 and REC.noted(f"t:{NEW_THREAD}") == []
        # Bounded: a long first reply keeps the newest STEPS_MAX, the chat's
        # later steps last.
        REC._reset_for_tests()
        for _ in range(REC.STEPS_MAX):
            T.note_steps(first, ("press", "Word wrap", {}))
        T.note_steps(later, ("press", "Delete", {}))
        REC.link_turn("turn-35c-order", NEW_THREAD)
        kept = REC.noted(f"t:{NEW_THREAD}")
        assert len(kept) == REC.STEPS_MAX and kept[-1]["control"]["name"] == "Delete"
    finally:
        REC._reset_for_tests()


def test_a_step_noted_while_a_task_is_being_saved_stays_for_the_next_save(platform, desk, tmp_path, monkeypatch):
    """A save clears the steps it read, and only those: a step the chat
    noted while the file was being written stays."""
    ctx = T.chat_ctx(platform, tmp_path, "turn-35c-meanwhile")
    T.note_steps(ctx, ("press", "Word wrap", {}))
    real = REC.clean_checks

    def meanwhile(raw):
        T.note_steps(ctx, ("press", "Delete", {}))
        return real(raw)

    monkeypatch.setattr(REC, "clean_checks", meanwhile)
    saved = REC.save_task(platform.config.home, REC.chat_key(ctx), ctx, name=T.TASK, checks=T.CHECKS)
    assert [s["control"]["name"] for s in saved.steps] == ["Word wrap"]
    assert [s["control"]["name"] for s in REC.noted(REC.chat_key(ctx))] == ["Delete"]



def test_steps_are_kept_for_the_hours_the_refusal_says_and_joined_steps_are_as_new_as_the_newest(
    platform, tmp_path, monkeypatch
):
    """The refusal says how long Jarvis keeps a chat's steps; that is how long
    they are kept. Steps a link joins are as old as the newest of them."""
    from types import SimpleNamespace

    clock = [1000.0]
    monkeypatch.setattr(REC, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    REC._reset_for_tests()
    try:
        assert f"for up to {int(REC.KEEP_S // 3600)} hours" in REC.NOTHING
        first = T.chat_ctx(platform, tmp_path, "turn-35c-clock", thread="")
        later = T.chat_ctx(platform, tmp_path, "turn-35c-clock-2", thread=NEW_THREAD)
        T.note_steps(first, ("press", "Word wrap", {}))
        clock[0] += 100
        T.note_steps(later, ("press", "Delete", {}))
        REC.link_turn("turn-35c-clock", NEW_THREAD)
        clock[0] = 1000.0 + REC.KEEP_S + 50
        assert len(REC.noted(f"t:{NEW_THREAD}")) == 2
        clock[0] = 1000.0 + 100 + REC.KEEP_S + 1
        assert REC.noted(f"t:{NEW_THREAD}") == [] and not REC.has_steps(f"t:{NEW_THREAD}")
    finally:
        REC._reset_for_tests()
