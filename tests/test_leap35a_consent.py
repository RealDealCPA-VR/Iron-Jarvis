"""Next leaps 35-a, D-35.2: Jarvis asks ONCE per program before it reads a
window of it, and keeps the answer.

Through the shipped ``desktop_look`` and the real risk door (a chat-page
turn's resolver, registered the way the stream lane registers it), the real
``desktopapp`` table on SQLite, and a pretend child (it reads nothing on this
PC):

* the first look asks once, with the "program" reason; Allow keeps ``read``
  and the window is read; later looks do not ask;
* No keeps ``off`` and nothing is read, then or later;
* a card that was stopped writes nothing;
* a program whose publisher changed, or the same name from a new path, is
  asked about again;
* an answer never writes over a switch the user flipped while the card was
  open; two looks at once ask once;
* only a chat in Iron Jarvis on this PC may read (not a coding tool over the
  outward connection, not a turn that cannot ask);
* the border events (``desktop.reading`` start and end) frame the read, the
  end even when the read fails;
* ``desktop_program_off`` switches a program off from chat; its Undo puts
  reading back only on a person's press.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core import approvals, risk_door
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import tools as desktop_tools
from iron_jarvis.settings import records as RR
from iron_jarvis.settings import records_desktop as RD

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})


async def _look(tool: Any, tmp_path: Any, answers: Any, args: "dict[str, Any] | None" = None, **ctx: Any) -> Any:
    turn = open_chat_turn(answers)
    try:
        return await tool.execute(args or {"program": "Notes"}, H.ctx(tmp_path, turn, **ctx))
    finally:
        close_chat_turn(turn)


def _setup(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, windows: "list[dict[str, Any]] | None" = None) -> Any:
    child = H.FakeChild(windows if windows is not None else [H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    store = H.store(tmp_path)
    bus = H.Bus()
    return child, store, bus, desktop_tools.DesktopLookTool(store, bus)


def test_the_program_question_is_a_safety_reason() -> None:
    assert desktop_tools.ONCE_REASON == risk_door.PROGRAM_REASON == "program"
    assert "program" in approvals.SAFETY_REASONS
    assert risk_door.reason_of(SimpleNamespace(once_reason="program")) == "program"
    assert risk_door.reason_of(SimpleNamespace(once_reason="anything else")) == risk_door.REASON


async def test_allow_asks_once_keeps_read_and_reads(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    answers = H.Answers("allow")
    res = await _look(tool, tmp_path, answers)
    assert res.ok is True, res.error
    assert "[edit] Note = milk, eggs" in res.output and "[button] Export" in res.output
    assert len(answers.asked) == 1
    asked = answers.asked[0]
    assert asked["once_reason"] == "program" and asked["name"] == "desktop_look"
    assert asked["reason"].startswith("Let Jarvis read windows of Notes?")
    assert "from Example Software" in asked["reason"]
    row = store.get(H.NOTES["path"])
    assert row["access"] == "read" and row["publisher"] == "Example Software" and row["name"] == "Notes"
    assert row["last_used_at"] is not None
    assert child.ops() == ["windows", "look"]
    look = child.requests[1]
    assert look["window"] == H.NOTES["id"] and look["pid"] == H.NOTES["pid"] and look["path"] == H.NOTES["path"]
    # The border: start then end, one read id, the window's place.
    assert [e[0] for e in bus.events] == ["desktop.reading", "desktop.reading"]
    start, end = bus.events[0][1], bus.events[1][1]
    assert start["state"] == "start" and end["state"] == "end" and start["id"] == end["id"]
    assert start["rect"] == H.NOTES["rect"]
    # Asked once: the second look reads without a question.
    again = H.Answers("deny")
    res2 = await _look(tool, tmp_path, again)
    assert res2.ok is True and again.asked == []


async def test_no_keeps_off_and_nothing_is_read(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    res = await _look(tool, tmp_path, H.Answers("deny"))
    assert res.ok is False
    assert res.output == desktop_tools.DECLINED.format(name="Notes")
    assert store.get(H.NOTES["path"])["access"] == "off"
    assert child.ops() == ["windows"] and bus.events == []
    # Kept: the next look refuses without asking.
    again = H.Answers("allow")
    res2 = await _look(tool, tmp_path, again)
    assert res2.ok is False and res2.output == desktop_tools.OFF.format(name="Notes")
    assert again.asked == [] and child.ops() == ["windows", "windows"]


async def test_a_stopped_card_writes_nothing(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    res = await _look(tool, tmp_path, H.Answers("stop"))
    assert res.ok is False and res.output == desktop_tools.NOT_ANSWERED.format(name="Notes")
    assert store.all() == [] and child.ops() == ["windows"]


async def test_a_changed_publisher_asks_again(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    child.windows = [{**H.NOTES, "publisher": "Someone Else Ltd"}]
    answers = H.Answers("deny")
    res = await _look(tool, tmp_path, answers)
    assert len(answers.asked) == 1 and "its publisher changed since you answered" in answers.asked[0]["reason"]
    assert res.ok is False and child.ops() == ["windows"]
    row = store.get(H.NOTES["path"])
    assert row["access"] == "off" and row["publisher"] == "Someone Else Ltd"


async def test_the_same_name_from_a_new_path_asks_again(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    moved = {**H.NOTES, "path": r"D:\Elsewhere\notes.exe", "id": "w909", "hwnd": 909}
    child, store, bus, tool = _setup(tmp_path, monkeypatch, [moved])
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    answers = H.Answers("allow")
    res = await _look(tool, tmp_path, answers)
    assert res.ok is True and len(answers.asked) == 1
    assert r"D:\Elsewhere\notes.exe" in answers.asked[0]["reason"]
    assert {r["program_path"] for r in store.all()} == {H.NOTES["path"].casefold(), moved["path"].casefold()}


async def test_an_answer_never_writes_over_a_switch_flipped_meanwhile(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    store.answer(H.NOTES["path"], name="Notes", publisher="Old Publisher", access="read", expect=None)

    async def flip_then_allow(req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        # While the card is open the user switches Notes off in Settings.
        store.switch(H.NOTES["path"], "off")
        return risk_door.Verdict(True)

    res = await _look(tool, tmp_path, flip_then_allow)
    assert res.ok is False and res.output == desktop_tools.CHANGED_MEANWHILE.format(name="Notes")
    row = store.get(H.NOTES["path"])
    assert row["access"] == "off" and row["publisher"] == "Old Publisher"
    assert child.ops() == ["windows"]


async def test_two_looks_at_once_ask_once(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    asked: list[str] = []
    gate = asyncio.Event()

    async def slow_allow(req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        asked.append(req.reason)
        await gate.wait()
        return risk_door.Verdict(True)

    turn = open_chat_turn(slow_allow)
    try:
        c = H.ctx(tmp_path, turn)
        first = asyncio.create_task(tool.execute({"program": "Notes"}, c))
        second = asyncio.create_task(tool.execute({"program": "notes.exe"}, c))
        for _ in range(50):
            if asked:
                break
            await asyncio.sleep(0)
        gate.set()
        r1, r2 = await asyncio.gather(first, second)
    finally:
        close_chat_turn(turn)
    assert len(asked) == 1
    assert r1.ok is True and r2.ok is True
    assert child.ops().count("look") == 2


@pytest.mark.parametrize(
    "where",
    ["no chat turn", "cannot ask", "coding tool over the outward connection"],
)
async def test_only_a_chat_in_iron_jarvis_on_this_pc_reads(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    answers = H.Answers("allow")
    if where == "no chat turn":
        res = await tool.execute({"program": "Notes"}, H.ctx(tmp_path, "turn-not-registered"))
    elif where == "cannot ask":
        res = await _look(tool, tmp_path, answers, cannot_ask=True)
    else:
        res = await _look(tool, tmp_path, answers, session_id="mcp:code-tool")
    assert res.ok is False and res.output == desktop_tools.NOT_HERE
    assert child.ops() == [] and answers.asked == [] and store.all() == []
    windows = desktop_tools.DesktopWindowsTool(store, bus)
    res_w = await windows.execute({}, H.ctx(tmp_path, "turn-not-registered"))
    assert res_w.ok is False and child.ops() == []


async def test_the_border_closes_when_the_read_fails(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    child.fail_look = {"ok": False, "code": "no_answer", "error": desktop_client.NO_ANSWER}
    res = await _look(tool, tmp_path, H.Answers())
    assert res.ok is False and res.output == desktop_client.NO_ANSWER
    assert [e[1]["state"] for e in bus.events] == ["start", "end"]


async def test_the_border_closes_when_the_turn_stops_mid_read(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    child, store, bus, tool = _setup(tmp_path, monkeypatch)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    child.raise_look = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _look(tool, tmp_path, H.Answers())
    assert [e[1]["state"] for e in bus.events] == ["start", "end"]


async def test_titles_are_shown_only_for_allowed_programs(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    other = H.window(150, r"C:\Programs\Mail\mail.exe", title="Letter to a friend - Mail", product="Mail")
    child, store, bus, _ = _setup(tmp_path, monkeypatch, [H.NOTES, other])
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.answer(other["path"], name="Mail", publisher="", access="off", expect=None)
    res = await _look(desktop_tools.DesktopWindowsTool(store, bus), tmp_path, H.Answers())
    assert res.ok is True
    assert "- Notes: may read." in res.output and "w101: Shopping list - Notes" in res.output
    assert "- Mail: switched off (1 window)." in res.output and "Letter to a friend" not in res.output
    # A look by a title matches only an allowed program's title.
    tool = desktop_tools.DesktopLookTool(store, bus)
    assert (await _look(tool, tmp_path, H.Answers(), {"program": "Letter to a friend"})).output == desktop_tools.NO_WINDOW


async def test_a_program_replaced_by_another_publisher_shows_no_titles(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """35-a review round 5: the saved Allow is about the program the user
    answered about. The same program file from another publisher is a new
    program: desktop_windows lists it by name only, and says it asks again."""
    replaced = {**H.NOTES, "publisher": "Someone Else Ltd"}
    child, store, bus, _ = _setup(tmp_path, monkeypatch, [replaced])
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    res = await _look(desktop_tools.DesktopWindowsTool(store, bus), tmp_path, H.Answers())
    assert res.ok is True
    assert "Shopping list" not in res.output and "w101" not in res.output
    assert f"- Notes: {desktop_tools.ASKS_AGAIN} (1 window)." in res.output
    assert child.ops() == ["windows"]
    # The control: from the publisher the user answered about, it shows.
    child.windows = [dict(H.NOTES)]
    res = await _look(desktop_tools.DesktopWindowsTool(store, bus), tmp_path, H.Answers())
    assert "w101: Shopping list - Notes" in res.output


async def test_a_look_by_title_needs_the_same_publisher(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """35-a review round 5: a look named by a window's TITLE matches only a
    window its saved answer is about (same publisher), so a replaced
    program's titles are not matched before the card asks again."""
    replaced = {**H.NOTES, "publisher": "Someone Else Ltd"}
    child, store, bus, tool = _setup(tmp_path, monkeypatch, [replaced])
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    answers = H.Answers("allow")
    res = await _look(tool, tmp_path, answers, {"program": "Shopping list"})
    assert res.output == desktop_tools.NO_WINDOW
    assert child.ops() == ["windows"] and answers.asked == []
    # The control: the same title from the publisher the user answered about.
    child.windows = [dict(H.NOTES)]
    res = await _look(tool, tmp_path, H.Answers(), {"program": "Shopping list"})
    assert res.ok is True and child.ops()[-1] == "look"


async def test_desktop_programs_lists_answers_and_the_never_list(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="", access="read", expect=None)
    store.never_add("mail.exe")
    tool = desktop_tools.DesktopProgramsTool(store)
    res = await tool.execute({}, H.ctx(tmp_path, "any"))
    assert res.ok is True
    assert "- Notes: may read." in res.output
    assert "password managers" in res.output and "added by you: mail.exe" in res.output
    # Review round 1: payment details are on the fixed list the user is told.
    assert "password and payment fields" in res.output and "card numbers" in res.output
    assert (await tool.execute({}, H.ctx(tmp_path, "any", session_id="mcp:x"))).ok is False


# ------------------------------------------------------- off from chat --


async def test_off_from_chat_and_its_undo_needs_a_press(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    path = H.NOTES["path"]
    store.answer(path, name="Notes", publisher="", access="read", expect=None)
    platform = SimpleNamespace(desktop_programs=store)
    tool = RD.DesktopProgramOffTool(platform)
    args = {"program": "Notes"}
    desc = await tool.capture_undo(args, H.ctx(tmp_path, "any"))
    res = await tool.execute(args, H.ctx(tmp_path, "any"))
    assert res.ok is True and store.get(path)["access"] == "off"
    assert res.data["record_change"]["old"] == "read" and res.data["record_change"]["new"] == "off"
    stored = json.loads(desc["pre_inline"])
    assert stored["record"] == "desktop_program" and "pressed" not in stored
    # Not pressed (a model's Undo): refused, still off.
    with pytest.raises(RR.RecordError) as err:
        RR.restore(platform, stored)
    assert str(err.value) == RD.PRESS_TO_UNDO and store.get(path)["access"] == "off"
    # A person's press puts reading back.
    assert RR.restore(platform, {**stored, "pressed": True}) == "undo: Jarvis may read Notes again"
    assert store.get(path)["access"] == "read"
    # Off again, then onto the never list: the press puts nothing back.
    await tool.execute(args, H.ctx(tmp_path, "any"))
    store.never_add("notes")
    with pytest.raises(RR.RecordError) as err:
        RR.restore(platform, {**stored, "pressed": True})
    assert "never touches" in str(err.value) and store.get(path)["access"] == "off"


async def test_off_from_chat_refuses_what_it_cannot_name(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    tool = RD.DesktopProgramOffTool(SimpleNamespace(desktop_programs=store))
    res = await tool.execute({"program": "Notes"}, H.ctx(tmp_path, "any"))
    assert res.ok is False and res.error == RD.WHICH
    store.answer(H.NOTES["path"], name="Notes", publisher="", access="off", expect=None)
    res = await tool.execute({"program": "notes"}, H.ctx(tmp_path, "any"))
    assert res.ok is False and "already switched off" in res.error
    # It has no way to switch one on.
    assert set(tool.input_schema["properties"]) == {"program"}


# ------------------------------------------------- the words that arm them --


@pytest.mark.parametrize(
    "text",
    [
        "What does the export screen in the notes program say?",
        "which programs are open?",
        "Read the window of Notepad for me",
        "What's in the Notepad window?",
        # Review round 1: the way most people ask, "<program> window".
        "What does the Notepad window say?",
        "read the Notepad window",
        "What is the Calculator window showing?",
        "check the Paint dialog",
        "What does the error message in Calculator say?",
    ],
)
def test_words_about_a_program_window_arm_the_readers(text: str) -> None:
    from iron_jarvis.tools.autoselect import wants_desktop

    assert wants_desktop(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "What does this web page say?",
        "Write a program that sorts a list",
        "Open the website and read the window size",
        "Make the React window component bigger",
        "Summarize this PDF",
        "read the window size",
        "What does the error message in the log say?",
        "What does the error message in my email say?",
        "What is the keyboard shortcut to look at my desktop?",
    ],
)
def test_other_words_do_not(text: str) -> None:
    from iron_jarvis.tools.autoselect import wants_desktop

    assert wants_desktop(text) is False


def test_programs_talk_and_a_stop_arm_the_reader_and_the_switch() -> None:
    names = ["Notes", "notes.exe"]
    assert RD.tools_for("Which programs can Jarvis read?", names) == ["desktop_programs"]
    assert RD.tools_for("Stop reading Notes", names) == ["desktop_programs", "desktop_program_off"]
    assert RD.tools_for("Should I stop reading Notes?", names) == ["desktop_programs"]
    # A program Jarvis never asked about is not a stop it can serve.
    assert RD.tools_for("Stop reading Mail", names) == []
    assert RD.tools_for("Summarize my notes", names) == []


# --------------------------------- one transaction holds the writer slot --
# Review round 3: pysqlite runs a leading SELECT outside any transaction, so a
# check and its write were two steps another writer could commit between. Each
# write now takes SQLite's writer slot BEFORE its first read: a second writer
# that tries to commit between the check and the write is turned away, and so
# can never be written over.


def _interloper(db_file: Any, *statements: tuple[str, tuple[Any, ...]]) -> bool:
    """Run ``statements`` from another connection, waiting for nothing.
    True when they committed, False when the writer slot was held."""
    import sqlite3

    con = sqlite3.connect(str(db_file), timeout=0)
    try:
        for sql, args in statements:
            con.execute(sql, args)
        con.commit()
        return True
    except sqlite3.OperationalError as exc:
        assert "locked" in str(exc) or "busy" in str(exc), exc
        return False
    finally:
        con.close()


def test_a_card_answer_holds_the_writer_slot_from_its_check(tmp_path: Any, monkeypatch: Any) -> None:
    from iron_jarvis.core.db import make_engine
    from iron_jarvis.desktop import programs as P

    db_file = tmp_path / "programs.db"
    store = P.DesktopPrograms(make_engine(db_file))
    path = r"c:\apps\notes\notes.exe"
    shown = store.answer(path, name="Notes", publisher="Notes Co", access="off", expect=None)
    assert shown is not None
    landed: list[bool] = []
    real_same = P._same

    def same_then_another_writer(now: Any, expect: Any) -> bool:
        ok = real_same(now, expect)
        landed.append(
            _interloper(db_file, ("UPDATE desktopapp SET publisher = ? WHERE program_path = ?", ("Other Co", path)))
        )
        return ok

    monkeypatch.setattr(P, "_same", same_then_another_writer)
    after = store.answer(path, name="Notes", publisher="Notes Co", access="read", expect=shown)
    assert landed == [False], "another writer committed between the card's check and its write"
    assert after is not None and after["access"] == "read" and after["publisher"] == "Notes Co"


def test_a_settings_switch_holds_the_writer_slot_from_its_check(tmp_path: Any, monkeypatch: Any) -> None:
    from iron_jarvis.core.db import make_engine
    from iron_jarvis.desktop import never as N
    from iron_jarvis.desktop import programs as P

    db_file = tmp_path / "programs.db"
    store = P.DesktopPrograms(make_engine(db_file))
    path = r"c:\apps\notes\notes.exe"
    store.answer(path, name="Notes", publisher="", access="off", expect=None)
    landed: list[bool] = []
    real_hit = N.never_hit

    def hit_then_never_listed(*args: Any, **kwargs: Any) -> Any:
        got = real_hit(*args, **kwargs)
        # The never list gains this program, and its row goes off, meanwhile.
        landed.append(
            _interloper(
                db_file,
                ("INSERT INTO desktopnever (name, created_at) VALUES (?, ?)", ("notes.exe", "2026-01-01 00:00:00")),
                ("UPDATE desktopapp SET access = 'off' WHERE program_path = ?", (path,)),
            )
        )
        return got

    monkeypatch.setattr(N, "never_hit", hit_then_never_listed)
    after = store.switch(path, "read")
    assert landed == [False], "another writer committed between the switch's check and its write"
    assert after["access"] == "read"
    assert store.never_names() == []
