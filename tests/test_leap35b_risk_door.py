"""Next leaps 35-b: every action in another program's window passes the ONE
risk door, and the program's acting answer is its own.

Through the shipped ``desktop_press`` / ``desktop_type`` / ``desktop_choose``
/ ``desktop_key`` (``desktop/acting._ActTool.execute``, the one acting
path), the real ``browser/risk.browser_risk_decision`` in its desktop form,
the real risk door (a chat-page turn's resolver, registered the way the
stream lane registers it), the real ``desktopapp`` table on SQLite, a
pretend reading child and a pretend acting child (nothing on this PC is read
or touched):

* a button named "Delete invoice" asks, every time, with the door's "page"
  reason; No: the acting child is never asked; Allow: one action;
* "Export" does not ask; Enter in a box asks (what it submits is not known);
  "Yes" in a dialog titled "Delete 3 files?" asks;
* the deny floor: an agent's own settings cannot allow the four, the
  default asks, a low-trust run is refused them, a script cannot call them;
* acting is asked about ONCE per program ("program" reason), separately from
  reading; No keeps it to reading, kept and not asked again; Settings' Read
  and act answers it;
* only on what a look in the SAME reply read; only in a chat on this PC; not
  while Emergency stop is on;
* typed text is never kept (the ledger's arguments);
* a lost answer is an unknown outcome, said so, never tried again.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.browser import risk as R
from iron_jarvis.core import risk_door
from iron_jarvis.core.trust import LOW_TRUST_DENY
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools
from iron_jarvis.tools.base import RiskClass
from iron_jarvis.tools.permissions import DENY_FLOOR_TOOLS, PermissionEngine, PermissionMode

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

ACTS = ("desktop_press", "desktop_type", "desktop_choose", "desktop_key")

NODES = [
    {"depth": 0, "role": "window", "name": "Invoices - Notes", "enabled": True, "id": "42.1"},
    {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"},
    {"depth": 1, "role": "button", "name": "Delete invoice", "enabled": True, "id": "42.1.3"},
    {"depth": 1, "role": "edit", "name": "Amount", "enabled": True, "id": "42.1.4", "value": "12"},
    {"depth": 1, "role": "edit", "name": "Password", "enabled": True, "id": "42.1.5", "value": "(not read)",
     "password": True},
    {"depth": 1, "role": "combo box", "name": "Month", "enabled": True, "id": "42.1.6"},
    {"depth": 1, "role": "window", "name": "Delete 3 files?", "enabled": True, "id": "42.1.7"},
    {"depth": 2, "role": "button", "name": "Yes", "enabled": True, "id": "42.1.7.1"},
    {"depth": 1, "role": "button", "name": "Archive", "enabled": False, "id": "42.1.8"},
    # A private field whose name says nothing: kept unread by its flag alone.
    {"depth": 1, "role": "edit", "name": "Field 2", "enabled": True, "id": "42.1.9", "value": "(not read)",
     "password": True},
]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


def _setup(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, access: str = "act", config: Any = None
) -> tuple[Any, Any, Any, Any, dict[str, Any]]:
    reader = H.FakeChild([H.NOTES], [dict(n) for n in NODES])
    monkeypatch.setattr(desktop_client, "ask", reader)
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    if access == "act":
        store.switch(H.NOTES["path"], "act")
    bus = H.Bus()
    look = desktop_tools.DesktopLookTool(store, bus)
    tools = {t.name: t for t in acting.acting_tools(store, bus, config=config)}
    return act, store, bus, look, tools


async def _act(
    tmp_path: Any, answers: Any, look: Any, tool: Any, args: dict[str, Any], *, read: bool = True, **ctx: Any
) -> Any:
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(tmp_path, turn, **ctx)
        if read:
            seen = await look.execute({"program": "Notes"}, c)
            assert seen.ok is True, seen.error
        return await tool.execute(args, c)
    finally:
        close_chat_turn(turn)


# ------------------------------------------------------------ the risk door --


async def test_delete_invoice_asks_through_the_real_door_and_no_does_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, _store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    answers = H.Answers("deny")
    res = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "42.1.3"})
    assert res.ok is False
    assert len(answers.asked) == 1
    asked = answers.asked[0]
    assert asked["once_reason"] == risk_door.REASON == "page"
    assert asked["name"] == "desktop_press"
    assert "Pressing Delete invoice in Notes" in asked["reason"] and "delete" in asked["reason"].lower()
    assert "Nothing was done in Notes" in res.error and risk_door.DECLINED_TAIL in res.error
    assert act.requests == []  # the acting child was never asked
    assert res.data["risk"]["tool"] == "desktop_press" and res.data["risk"]["base"] == "page_action"


async def test_delete_invoice_allowed_acts_once_and_asks_again_next_time(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, _store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    answers = H.Answers("allow", "deny")
    first = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "42.1.3"})
    assert first.ok is True, first.error
    assert len(act.requests) == 1
    sent = act.requests[0]
    assert sent["op"] == "act" and sent["action"] == "press"
    assert sent["element"] == {"id": "42.1.3", "name": "Delete invoice", "role": "button"}
    assert sent["window"] == "w101" and sent["pid"] == H.NOTES["pid"] and sent["path"] == H.NOTES["path"]
    # Every time: the Allow was for that one press.
    again = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "42.1.3"})
    assert again.ok is False and len(answers.asked) == 2 and len(act.requests) == 1


async def test_export_does_not_ask(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    act, _store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    answers = H.Answers()
    res = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is True, res.error
    assert answers.asked == [] and len(act.requests) == 1
    assert "Done: Pressing Export in Notes." in res.output


async def test_enter_in_a_box_asks_and_yes_in_a_delete_dialog_asks(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, _store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    answers = H.Answers("deny", "deny", "deny")
    enter = await _act(tmp_path, answers, look, tools["desktop_key"],
                       {"program": "Notes", "control": "42.1.4", "key": "Enter"})
    assert enter.ok is False
    assert 'press Enter in "Amount"' in answers.asked[0]["reason"]
    yes = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "42.1.7.1"})
    assert yes.ok is False
    assert 'the window it is in reads "Delete 3 files?"' in answers.asked[1]["reason"]
    # A word that reads as paying, in the list's own name, asks too.
    pay = await _act(tmp_path, answers, look, tools["desktop_choose"],
                     {"program": "Notes", "control": "42.1.6", "option": "Pay now"})
    assert pay.ok is False and "Pay now" in answers.asked[2]["reason"]
    assert act.requests == []
    # A key that is not on the short list is refused before anything.
    odd = await _act(tmp_path, H.Answers(), look, tools["desktop_key"],
                     {"program": "Notes", "control": "42.1.4", "key": "Alt+F4"})
    assert odd.ok is False and "Jarvis presses only these keys" in odd.error and act.requests == []


def test_the_door_reads_the_desktop_form() -> None:
    for name in ACTS:
        assert R.base_risk(name) is RiskClass.PAGE_ACTION
    d = R.browser_risk_decision("desktop_press", target_label="Delete invoice", target_element={"role": "button"})
    assert d.requires_approval is True
    d = R.browser_risk_decision("desktop_press", target_label="Export", target_element={"role": "button"})
    assert d.requires_approval is False
    d = R.browser_risk_decision("desktop_press", target_label="Yes", target_element={"role": "button"},
                                window_title="Confirm Save As")
    assert d.requires_approval is True and "Confirm Save As" in d.reason
    # A press with no name and nothing read asks (the target could not be checked).
    d = R.browser_risk_decision("desktop_press", target_label="", target_element=None)
    assert d.requires_approval is True
    # The browser's own tables are unchanged by the desktop form.
    assert not set(ACTS) & set(R.BASE_RISK) and R.STATE_CHANGING_TOOLS.isdisjoint(ACTS)


# ----------------------------------------------------------- the deny floor --


@pytest.mark.parametrize("name", ACTS)
def test_an_agents_own_settings_cannot_allow_acting(name: str) -> None:
    from iron_jarvis.core.config import default_permissions

    assert name in DENY_FLOOR_TOOLS
    base = default_permissions()
    assert base[name] == "ask"
    engine = PermissionEngine(base)
    assert engine.mode_for(name, {name: "allow"}) is PermissionMode.ASK
    # With nobody to ask (a headless run), that ask refuses.
    assert engine.authorize(name, {}, {name: "allow"}).allowed is False
    assert name in LOW_TRUST_DENY


def test_a_script_cannot_call_the_acting_tools() -> None:
    from iron_jarvis.tools.tool_script import NOT_FROM_A_SCRIPT

    assert set(ACTS) <= set(NOT_FROM_A_SCRIPT)


# ------------------------------------------------- the program's own answer --


async def test_acting_is_asked_once_per_program_and_kept(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch, access="read")
    answers = H.Answers("allow")
    res = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is True, res.error
    assert len(answers.asked) == 1
    assert answers.asked[0]["once_reason"] == risk_door.PROGRAM_REASON
    assert answers.asked[0]["reason"].startswith("Let Jarvis act in windows of Notes?")
    row = store.get(H.NOTES["path"])
    assert row["access"] == "act" and row["act_asked"] is True
    again = await _act(tmp_path, H.Answers(), look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert again.ok is True and len(act.requests) == 2


async def test_no_keeps_reading_and_is_not_asked_again(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch, access="read")
    answers = H.Answers("deny")
    res = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is False and "You let Jarvis read Notes but not act in it" in res.error
    row = store.get(H.NOTES["path"])
    assert row["access"] == "read" and row["act_asked"] is True
    later = H.Answers("allow")
    res = await _act(tmp_path, later, look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is False and later.asked == [] and act.requests == []
    # Reading still works after a No to acting.
    turn = open_chat_turn(H.Answers())
    try:
        assert (await look.execute({"program": "Notes"}, H.ctx(tmp_path, turn))).ok is True
    finally:
        close_chat_turn(turn)


async def test_a_stopped_card_writes_nothing(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch, access="read")
    res = await _act(tmp_path, H.Answers("stop"), look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is False and "did not get your OK to act" in res.error
    row = store.get(H.NOTES["path"])
    assert row["access"] == "read" and row["act_asked"] is False and act.requests == []


def test_the_acting_answer_lands_only_on_the_row_that_was_asked_about(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    path = H.NOTES["path"]
    store.answer(path, name="Notes", publisher="Example Software", access="read", expect=None)
    asked = store.get(path)
    # The user switched it off in Settings while the card was open.
    store.switch(path, "off")
    assert store.answer_act(path, allow=True, expect=asked) is None
    assert store.get(path)["access"] == "off"
    # Settings' "Read only" is an answer about acting too; "Read and act" acts.
    store.switch(path, "read", answers_act=True)
    assert store.get(path)["act_asked"] is True
    store.switch(path, "act")
    assert store.get(path)["access"] == "act"
    # A new reading answer (its publisher changed) asks about acting again.
    store.answer(path, name="Notes", publisher="Someone Else", access="read", expect=store.get(path))
    assert store.get(path)["act_asked"] is False and store.get(path)["access"] == "read"


async def test_a_program_added_to_the_never_list_while_the_card_was_open_is_not_acted_in(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch, access="read")

    class AddsNever(H.Answers):
        async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
            store.never_add("notes.exe")
            return await super().__call__(req, ctx, name=name, args=args)

    res = await _act(tmp_path, AddsNever("allow"), look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is False and act.requests == []
    assert store.get(H.NOTES["path"])["access"] == "off"


# ------------------------------------------------------------ where and what --


async def test_only_on_what_a_look_in_the_same_reply_read(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    act, _store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    res = await _act(tmp_path, H.Answers(), look, tools["desktop_press"], {"program": "Notes", "control": "Export"},
                     read=False)
    assert res.ok is False and "Read the window first (desktop_look)" in res.error and act.requests == []
    # A control the look did not see, and one the program greys out.
    gone = await _act(tmp_path, H.Answers(), look, tools["desktop_press"], {"program": "Notes", "control": "99.9"})
    assert gone.ok is False and "No control in the window" in gone.error
    grey = await _act(tmp_path, H.Answers(), look, tools["desktop_press"], {"program": "Notes", "control": "42.1.8"})
    assert grey.ok is False and "not available right now" in grey.error
    assert act.requests == []


async def test_only_from_a_chat_on_this_pc_and_never_under_emergency_stop(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, store, bus, look, tools = _setup(tmp_path, monkeypatch)
    # A turn that cannot ask (no chat page): refused before anything.
    res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"},
                                              H.ctx(tmp_path, "turn-nobody-registered"))
    assert res.ok is False and "only from a chat in Iron Jarvis on this PC" in res.error
    # A coding tool connected to Iron Jarvis, and another computer's task, even
    # inside a chat-page turn: refused the same way.
    res = await _act(tmp_path, H.Answers(), look, tools["desktop_press"], {"program": "Notes", "control": "Export"},
                     read=False, session_id="mcp:code-tool")
    assert res.ok is False and "only from a chat in Iron Jarvis on this PC" in res.error
    turn = open_chat_turn(H.Answers())
    try:
        remote = H.ctx(tmp_path, turn)
        remote.origin = "remote:desk"  # how a task from another computer is marked (browser/tools._from_outside)
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, remote)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and "only from a chat in Iron Jarvis on this PC" in res.error
    # Emergency stop on.
    stopped = acting.DesktopPressTool(store, bus, config=SimpleNamespace(autonomy_kill_switch=True))
    res = await _act(tmp_path, H.Answers(), look, stopped, {"program": "Notes", "control": "Export"})
    assert res.ok is False and "Emergency stop is on" in res.error
    assert act.requests == []
    # ... refused BEFORE anything is asked: a program not yet answered about
    # acting gets no card, and a press that would ask gets none either.
    (tmp_path / "unasked").mkdir()
    act2, store2, bus2, look2, _tools2 = _setup(tmp_path / "unasked", monkeypatch, access="read")
    assert store2.get(H.NOTES["path"])["act_asked"] is False
    stopped2 = acting.DesktopPressTool(store2, bus2, config=SimpleNamespace(autonomy_kill_switch=True))
    asked = H.Answers("allow", "allow")
    res = await _act(tmp_path, asked, look2, stopped2, {"program": "Notes", "control": "Delete invoice"})
    assert res.ok is False and "Emergency stop is on" in res.error
    assert asked.asked == [] and act2.requests == []
    assert store2.get(H.NOTES["path"])["access"] == "read"


async def test_private_fields_are_never_typed_into_and_typed_text_is_never_kept(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, _store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    tool = tools["desktop_type"]
    res = await _act(tmp_path, H.Answers(), look, tool, {"program": "Notes", "control": "42.1.5", "text": "x"})
    assert res.ok is False and "never types into password fields" in res.error and act.requests == []
    # By its flag alone, whatever its name says.
    res = await _act(tmp_path, H.Answers(), look, tool, {"program": "Notes", "control": "42.1.9", "text": "x"})
    assert res.ok is False and "never types into password fields" in res.error and act.requests == []
    res = await _act(tmp_path, H.Answers(), look, tool, {"program": "Notes", "control": "Export", "text": "x"})
    assert res.ok is False and "is not a box text can be put in" in res.error
    res = await _act(tmp_path, H.Answers(), look, tool, {"program": "Notes", "control": "42.1.4", "text": "42.50"})
    assert res.ok is True, res.error
    assert act.requests[-1]["action"] == "set_value" and act.requests[-1]["value"] == "42.50"
    kept = tool.redact_args({"program": "Notes", "control": "42.1.4", "text": "42.50"})
    assert kept["text"] == "***REDACTED***" and kept["chars"] == 5 and "42.50" not in str(kept)


async def test_a_lost_answer_is_an_unknown_outcome_never_retried(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, _store, bus, look, tools = _setup(tmp_path, monkeypatch)
    act.answers = [{"ok": False, "code": "no_answer", "lost": True}]
    res = await _act(tmp_path, H.Answers(), look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is False and res.data["outcome"] == "unknown"
    assert "cannot tell whether" in res.error and "it was not tried again" in res.error
    assert len(act.requests) == 1
    # The overlay saw the action start and end, with the turn and the words.
    acting_events = [p for t, p in bus.events if t == acting.EVENT_ACTING]
    assert [p["state"] for p in acting_events] == ["start", "end"]
    assert acting_events[0]["words"] == "Pressing Export" and acting_events[0]["turn"]
    assert acting_events[1]["outcome"] == "unknown"


# ------------------------------------------- 35-b review: each guard alone --


async def test_a_program_added_to_the_never_list_after_the_look_is_refused_by_the_list_before_any_card(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The never list is read BEFORE the act answer: no card about acting is
    # shown for a program the list names, and the refusal is the list's own.
    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch, access="read")
    answers = H.Answers("allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        store.never_add("notes.exe")
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and "a program you added to the list of programs Jarvis never touches" in res.error
    assert answers.asked == [] and act.requests == []


async def test_a_program_added_to_the_never_list_just_after_its_row_was_read_is_not_acted_in(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The never list is read again AFTER the act answer: an addition that
    # lands after the row said "act" is honoured, and the child is never asked.
    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch)
    turn = open_chat_turn(H.Answers())
    try:
        c = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        real_get = store.get

        def get_then_add(path: Any) -> Any:
            row = real_get(path)
            store.never_add("notes.exe")
            return row

        monkeypatch.setattr(store, "get", get_then_add)
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and "a program you added to the list of programs Jarvis never touches" in res.error
    assert act.requests == []


def test_an_allow_is_never_written_for_a_program_the_fixed_never_list_names(tmp_path: Any) -> None:
    from sqlmodel import Session

    from iron_jarvis.desktop.programs import DesktopApp

    store = H.store(tmp_path)
    path = r"C:\Programs\Vault\vault.exe"
    # A row an older release wrote, before its publisher was on the fixed list.
    with Session(store._engine) as db:
        db.add(DesktopApp(program_path=path.casefold(), name="Vault", publisher="Bitwarden Inc.", access="read"))
        db.commit()
    asked = store.get(path)
    with pytest.raises(PermissionError):
        store.answer_act(path, allow=True, expect=asked)
    row = store.get(path)
    assert row["access"] == "read" and row["act_asked"] is False
    # A No switches nothing on, so it is kept.
    assert store.answer_act(path, allow=False, expect=asked)["act_asked"] is True


async def test_read_only_chosen_in_settings_is_an_answer_about_acting(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from fastapi import FastAPI

    from iron_jarvis.daemon.routes import desktop as routes

    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch, access="read")
    app = FastAPI()
    routes.register(app, SimpleNamespace(platform=SimpleNamespace(desktop_programs=store)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787") as c:
        r = await c.patch("/desktop/programs", json={"path": H.NOTES["path"], "access": "read"})
    assert r.status_code == 200, r.text
    answers = H.Answers("allow")
    res = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is False and "You let Jarvis read Notes but not act in it" in res.error
    assert answers.asked == [] and act.requests == []


async def test_the_undo_of_switching_a_program_off_from_chat_gives_acting_back(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from iron_jarvis.settings import records as RR
    from iron_jarvis.settings import records_desktop as RD

    act, store, _bus, look, tools = _setup(tmp_path, monkeypatch)  # Read and act
    platform = SimpleNamespace(desktop_programs=store)
    off = RD.DesktopProgramOffTool(platform)
    desc = await off.capture_undo({"program": "Notes"}, H.ctx(tmp_path, "any"))
    assert (await off.execute({"program": "Notes"}, H.ctx(tmp_path, "any"))).ok is True
    assert store.get(H.NOTES["path"])["access"] == "off"
    said = RR.restore(platform, {**json.loads(desc["pre_inline"]), "pressed": True})
    assert said == "undo: Jarvis may read and act in Notes again"
    row = store.get(H.NOTES["path"])
    assert row["access"] == "act" and row["act_asked"] is True
    answers = H.Answers()
    res = await _act(tmp_path, answers, look, tools["desktop_press"], {"program": "Notes", "control": "Export"})
    assert res.ok is True, res.error
    assert answers.asked == [] and len(act.requests) == 1
