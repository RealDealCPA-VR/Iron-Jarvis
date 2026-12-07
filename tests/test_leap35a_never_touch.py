"""Next leaps 35-a, D-35.1: the windows Jarvis never reads.

Each class on the fixed list is refused by ``desktop_look`` BEFORE the child
is asked to read anything (the child is only ever asked for the list of open
windows) and before any question is put to the user; the child checks the
list again on the window itself; a password field's value is never asked
for, so it can never appear in an answer; the user may add to the list and
never take anything off it.

The child here is a pretend one (``tests/_fakes/desktop_host.FakeChild``):
these tests never look into a window on the PC they run on.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import tools as desktop_tools
from iron_jarvis.desktop.never import CLASS_WORDS, LISTED, LISTED_FIELDS, never_hit, sensitive_field
from iron_jarvis.desktop.programs import DesktopPrograms

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

OWN_PID = 777


@pytest.fixture(autouse=True)
def _fresh_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {OWN_PID})


#: One window per class on the fixed list, found the way Windows shows it.
NEVER_WINDOWS: list[tuple[str, dict[str, Any]]] = [
    ("passwords", H.window(201, r"C:\Programs\KeePass\KeePass.exe", title="Database - KeePass")),
    ("passwords", H.window(202, r"C:\Programs\Vault\vaultapp.exe", publisher="AgileBits Inc.", product="Vault")),
    ("passwords", H.window(203, r"C:\Programs\Safe\safe.exe", product="Example Password Manager")),
    ("sign_in", H.window(204, r"C:\Windows\System32\consent.exe", title="User Account Control")),
    ("sign_in", H.window(205, r"C:\Programs\Some\host.exe", cls="Credential Dialog Xaml Host")),
    ("security", H.window(206, r"C:\Windows\System32\SecHealthUI.exe", title="Windows Security")),
    ("settings", H.window(207, r"C:\Windows\ImmersiveControlPanel\SystemSettings.exe", title="Settings")),
    ("credentials", H.window(208, r"C:\Windows\explorer.exe", title="Credential Manager")),
    ("credentials", H.window(209, r"C:\Windows\System32\control.exe", title="Control Panel")),
    ("admin", H.window(210, r"C:\Windows\regedit.exe", title="Registry Editor")),
    ("admin", H.window(211, r"C:\Windows\explorer.exe", title="User Accounts")),
    ("terminals", H.window(212, r"C:\Programs\Terminal\WindowsTerminal.exe", title="Windows PowerShell")),
    ("terminals", H.window(213, r"C:\Programs\Other\shellhost.exe", cls="ConsoleWindowClass")),
    ("terminals", H.window(214, r"C:\Programs\Other\termapp.exe", product="Fancy Terminal")),
    ("browsers", H.window(215, r"C:\Programs\Chrome\chrome.exe", title="Example Domain - Chrome")),
    ("browsers", H.window(216, r"C:\Programs\Fox\foxy.exe", cls="MozillaWindowClass")),
    ("iron_jarvis", H.window(217, r"C:\Programs\Iron Jarvis\Iron Jarvis.exe", title="Iron Jarvis")),
    ("iron_jarvis", H.window(218, r"C:\Programs\node\electron.exe", title="Iron Jarvis - Chat")),
    ("iron_jarvis", H.window(219, r"C:\Programs\Notes\notes.exe", title="Notes", pid=OWN_PID)),
    ("unknown", H.window(220, r"C:\Windows\System32\ApplicationFrameHost.exe", title="Calculator")),
    ("unknown", H.window(221, r"C:\Programs\Store\storeapp.exe", unresolved=True)),
]


def test_every_listed_class_has_a_window_here() -> None:
    covered = {key for key, _ in NEVER_WINDOWS}
    assert set(LISTED) <= covered, set(LISTED) - covered


@pytest.mark.parametrize(("key", "win"), NEVER_WINDOWS, ids=[f"{k}-{w['id']}" for k, w in NEVER_WINDOWS])
async def test_a_never_window_is_refused_before_the_child_reads(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, key: str, win: dict[str, Any]
) -> None:
    child = H.FakeChild([win, H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    answers = H.Answers("allow")
    store = H.store(tmp_path)
    bus = H.Bus()
    tool = desktop_tools.DesktopLookTool(store, bus)
    turn = open_chat_turn(answers)
    try:
        res = await tool.execute({"program": win["id"]}, H.ctx(tmp_path, turn))
    finally:
        close_chat_turn(turn)
    assert res.ok is False
    assert res.data.get("never") == key
    assert res.output == f"Jarvis never reads {CLASS_WORDS[key]}. Nothing was read."
    # The child was asked for the list of windows and NOTHING else.
    assert child.ops() == ["windows"]
    # No question was put to the user, nothing was written, no border drawn.
    assert answers.asked == []
    assert store.all() == []
    assert bus.events == []


async def test_a_never_window_named_by_its_program_is_refused_too(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    keepass = H.window(230, r"C:\Programs\KeePass\KeePass.exe", product="KeePass")
    child = H.FakeChild([keepass])
    monkeypatch.setattr(desktop_client, "ask", child)
    answers = H.Answers("allow")
    tool = desktop_tools.DesktopLookTool(H.store(tmp_path), H.Bus())
    turn = open_chat_turn(answers)
    try:
        res = await tool.execute({"program": "KeePass"}, H.ctx(tmp_path, turn))
    finally:
        close_chat_turn(turn)
    assert res.ok is False and res.data.get("never") == "passwords"
    assert child.ops() == ["windows"] and answers.asked == []


async def test_desktop_windows_names_a_never_program_without_its_titles(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_title = "Bank login - Example Bank - Chrome"
    child = H.FakeChild([H.window(240, r"C:\Programs\Chrome\chrome.exe", title=secret_title, product="Chrome"),
                         H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    tool = desktop_tools.DesktopWindowsTool(H.store(tmp_path), H.Bus())
    turn = open_chat_turn(H.Answers())
    try:
        res = await tool.execute({}, H.ctx(tmp_path, turn))
    finally:
        close_chat_turn(turn)
    assert res.ok is True
    assert "- Chrome: never touched (1 window)." in res.output
    assert secret_title not in res.output
    # A program not asked about yet is named by program only (no title).
    assert "- Notes: not asked yet (1 window)." in res.output
    assert "Shopping list" not in res.output
    assert child.ops() == ["windows"]


# ---------------------------------------------------------------- yours --


async def test_a_program_the_user_added_is_never_read(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store = H.store(tmp_path)
    assert store.never_add("Notes.EXE") == ("notes.exe", True)
    child = H.FakeChild([H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    answers = H.Answers("allow")
    tool = desktop_tools.DesktopLookTool(store, H.Bus())
    turn = open_chat_turn(answers)
    try:
        res = await tool.execute({"program": "Notes"}, H.ctx(tmp_path, turn))
    finally:
        close_chat_turn(turn)
    assert res.ok is False and res.data.get("never") == "yours"
    assert child.ops() == ["windows"] and answers.asked == []


class _AddWhileCardOpen(H.Answers):
    """The user adds ``name`` to the never list under Settings › Programs
    while the program's first card is open, then answers it."""

    def __init__(self, store: DesktopPrograms, name: str, *answers: Any) -> None:
        super().__init__(*answers)
        self.store = store
        self.name = name

    async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        self.store.never_add(self.name)
        return await super().__call__(req, ctx, name=name, args=args)


async def _look_notes(tool: Any, tmp_path: Any, answers: Any) -> Any:
    turn = open_chat_turn(answers)
    try:
        return await tool.execute({"program": "Notes"}, H.ctx(tmp_path, turn))
    finally:
        close_chat_turn(turn)


async def test_a_program_added_while_its_first_card_is_open_is_not_read(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 4: Allow pressed on a card whose program the user put on
    the never list meanwhile keeps nothing and reads nothing (the card's
    answer checks the list in its own transaction)."""
    store = H.store(tmp_path)
    child = H.FakeChild([H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    answers = _AddWhileCardOpen(store, "notes.exe", "allow")
    res = await _look_notes(desktop_tools.DesktopLookTool(store, H.Bus()), tmp_path, answers)
    assert len(answers.asked) == 1
    assert res.ok is False and res.data.get("never") == "yours", res.output
    assert res.output == never_hit(H.NOTES, ["notes.exe"]).refusal()
    assert child.ops() == ["windows"]
    # The Allow was not kept: no "may read" row for a never-listed program.
    assert store.get(H.NOTES["path"]) is None
    assert store.never_names() == ["notes.exe"]


async def test_a_program_added_after_its_row_was_read_is_not_read(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 4: the never list is read again after the answer, so an
    addition made after the look read the program's row still holds."""
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    real_get = store.get

    def get_then_added(path: Any) -> Any:
        row = real_get(path)
        store.never_add("notes")
        return row

    monkeypatch.setattr(store, "get", get_then_added)
    child = H.FakeChild([H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    answers = H.Answers("allow")
    res = await _look_notes(desktop_tools.DesktopLookTool(store, H.Bus()), tmp_path, answers)
    assert answers.asked == []
    assert res.ok is False and res.data.get("never") == "yours", res.output
    assert child.ops() == ["windows"]


async def test_the_child_checks_against_the_list_read_after_the_card(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 4: the never list the child re-checks is the one read
    after the card was answered, not the one read before it was shown."""
    store = H.store(tmp_path)
    child = H.FakeChild([H.NOTES])
    monkeypatch.setattr(desktop_client, "ask", child)
    answers = _AddWhileCardOpen(store, "other.exe", "allow")
    res = await _look_notes(desktop_tools.DesktopLookTool(store, H.Bus()), tmp_path, answers)
    assert res.ok is True, res.output
    assert child.ops() == ["windows", "look"]
    assert child.requests[1]["never"] == ["other.exe"]


def test_no_writer_switches_on_a_never_listed_program(tmp_path: Any) -> None:
    """Review round 4, the whole kind: every write that can set a program to
    "may read" (the card's answer, Settings' switch, ``set_access``) checks
    the never list in its own transaction; switching off still works."""
    store = H.store(tmp_path)
    path = H.NOTES["path"]
    shown = store.answer(path, name="Notes", publisher="Example Software", access="off", expect=None)
    store.never_add("notes.exe")
    with pytest.raises(PermissionError):
        store.answer(path, name="Notes", publisher="Example Software", access="read", expect=shown)
    with pytest.raises(PermissionError):
        store.switch(path, "read")
    for access in ("read", "act"):
        with pytest.raises(PermissionError):
            store.set_access(path, access)
    assert store.get(path)["access"] == "off"
    # A program the list does not name is still answered, and off still works.
    other = r"C:\Programs\Other\other.exe"
    assert store.answer(other, name="Other", publisher="", access="read", expect=None)["access"] == "read"
    assert store.set_access(other, "off")[1]["access"] == "off"
    assert store.answer(path, name="Notes", publisher="Example Software", access="off",
                        expect=store.get(path))["access"] == "off"


def test_adding_a_program_switches_its_row_off_and_it_cannot_be_switched_on(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    path = H.NOTES["path"]
    assert store.answer(path, name="Notes", publisher="Example Software", access="read", expect=None)
    store.never_add("Notes")
    assert store.get(path)["access"] == "off"
    with pytest.raises(PermissionError):
        store.switch(path, "read")
    assert store.get(path)["access"] == "off"
    # Adding the same name again changes nothing.
    assert store.never_add("notes") == ("notes", False)


def test_the_never_list_has_no_way_to_take_a_program_off(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    store.never_add("notes.exe")
    removers = [n for n in dir(DesktopPrograms) if "never" in n and any(
        w in n for w in ("remove", "delete", "drop", "clear", "pop", "unset", "off"))]
    assert removers == []
    app = FastAPI()
    from iron_jarvis.daemon.routes import desktop as routes

    routes.register(app, SimpleNamespace(platform=SimpleNamespace(desktop_programs=store)))
    methods = {(m, r.path) for r in app.routes if getattr(r, "path", "").startswith("/desktop/never")
               for m in getattr(r, "methods", set())}
    assert methods == {("POST", "/desktop/never")}
    with TestClient(app) as c:
        assert c.delete("/desktop/never", params={"name": "notes.exe"}).status_code == 405
        got = c.get("/desktop/programs").json()
    assert got["never_yours"] == ["notes.exe"]
    assert [w["key"] for w in got["never"]] == list(LISTED) + [k for k, _ in LISTED_FIELDS]
    # Review round 1 (D-35.1 names payments): the fixed list the user sees
    # says payment details are never read, and the field rule does it.
    payments = [w["words"] for w in got["never"] if "payment" in w["words"]]
    assert payments and all(x in payments[0] for x in ("card numbers", "security codes", "bank account numbers"))
    assert all(sensitive_field(n) for n in ("Card number", "Security code", "Account number", "IBAN"))


def test_settings_cannot_switch_on_a_program_on_the_never_list(tmp_path: Any) -> None:
    store = H.store(tmp_path)
    keepass = r"C:\Programs\KeePass\KeePass.exe"
    # A row that predates the list (written straight, as an older answer).
    store.answer(keepass, name="KeePass", publisher="", access="off", expect=None)
    app = FastAPI()
    from iron_jarvis.daemon.routes import desktop as routes

    routes.register(app, SimpleNamespace(platform=SimpleNamespace(desktop_programs=store)))
    with TestClient(app) as c:
        r = c.patch("/desktop/programs", json={"path": keepass, "access": "read"})
        assert r.status_code == 409, r.text
        assert "never touches" in r.json()["detail"]
        # 35-b: "Read and act" is a switch now, and the never list refuses it
        # like reading; anything else is not a switch at all.
        assert c.patch("/desktop/programs", json={"path": keepass, "access": "act"}).status_code == 409
        assert c.patch("/desktop/programs", json={"path": keepass, "access": "drive"}).status_code == 400
        assert c.post("/desktop/never", json={"name": "   "}).status_code == 400
    assert store.get(keepass)["access"] == "off"


# ------------------------------------------------- the child checks again --


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Any:
    from iron_jarvis import desktop_worker

    return desktop_worker


def _facts(win: dict[str, Any]) -> dict[str, Any]:
    return {**win}


def test_the_child_refuses_a_never_window_before_it_starts_reading(worker: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    win = H.window(250, r"C:\Programs\KeePass\KeePass.exe")
    monkeypatch.setattr(worker, "_window_facts", lambda hwnd: _facts(win))
    started: list[int] = []
    monkeypatch.setattr(worker, "_automation", lambda: started.append(1) or (_ for _ in ()).throw(AssertionError))
    out = worker.op_look({"op": "look", "window": "w250", "pid": win["pid"], "path": win["path"]})
    assert out["ok"] is False and out["code"] == "never" and out["never"] == "passwords"
    assert started == []


def test_the_child_honours_the_users_additions_and_iron_jarvis_pids(worker: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_window_facts", lambda hwnd: _facts(H.NOTES))
    monkeypatch.setattr(worker, "_automation", lambda: (_ for _ in ()).throw(AssertionError("read")))
    base = {"op": "look", "window": H.NOTES["id"], "pid": H.NOTES["pid"], "path": H.NOTES["path"]}
    out = worker.op_look({**base, "never": ["notes"]})
    assert out["code"] == "never" and out["never"] == "yours"
    out = worker.op_look({**base, "own_pids": [H.NOTES["pid"]]})
    assert out["code"] == "never" and out["never"] == "iron_jarvis"


def test_the_child_refuses_a_window_that_changed_program(worker: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_window_facts", lambda hwnd: _facts(H.NOTES))
    monkeypatch.setattr(worker, "_automation", lambda: (_ for _ in ()).throw(AssertionError("read")))
    out = worker.op_look({"op": "look", "window": H.NOTES["id"], "pid": 1, "path": H.NOTES["path"]})
    assert out["code"] == "changed"
    out = worker.op_look({"op": "look", "window": H.NOTES["id"], "pid": H.NOTES["pid"], "path": r"C:\other.exe"})
    assert out["code"] == "changed"


# ------------------------------------------------ a password is never read --

SECRET = "not-a-real-secret-35a"


class _El:
    """A UI Automation element for the child: records whether its value was
    ever asked for."""

    def __init__(self, ctype: int, name: str, *, value: str = "", auto_id: str = "", password: bool = False,
                 kids: "list[_El] | None" = None) -> None:
        self.CurrentControlType = ctype
        self.CurrentName = name
        self.CurrentAutomationId = auto_id
        self.CurrentIsPassword = password
        self.CurrentIsEnabled = True
        # Drawn by the program read (review round 1: the walk checks each
        # part's process; another program's part is test_leap35a_worker_walk).
        self.CurrentProcessId = H.NOTES["pid"]
        self._value = value
        self.kids = kids or []
        self.value_asked = 0
        self.parent: "_El | None" = None
        for k in self.kids:
            k.parent = self

    def GetCurrentPropertyValue(self, prop: int) -> Any:
        self.value_asked += 1
        return self._value

    def GetCurrentPattern(self, pid: int) -> Any:
        self.value_asked += 1
        return None

    def GetRuntimeId(self) -> list[int]:
        return [42, id(self) % 1000]


class _Walker:
    def GetFirstChildElement(self, el: _El) -> Any:
        return el.kids[0] if el.kids else None

    def GetNextSiblingElement(self, el: _El) -> Any:
        sibs = el.parent.kids if el.parent else []
        i = sibs.index(el)
        return sibs[i + 1] if i + 1 < len(sibs) else None


class _Uia:
    def __init__(self, root: _El) -> None:
        self.root = root
        self.ControlViewWalker = _Walker()

    def ElementFromHandle(self, hwnd: int) -> _El:
        return self.root


EDIT, WINDOW, BUTTON = 50004, 50032, 50000


def test_a_password_value_is_never_asked_for_and_never_in_the_answer(worker: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    pw = _El(EDIT, "Master password", value=SECRET, password=True)
    by_name = _El(EDIT, "Card number", value=SECRET + "-card")
    by_id = _El(EDIT, "Code", value=SECRET + "-otp", auto_id="otpInput")
    plain = _El(EDIT, "Note", value="milk, eggs")
    root = _El(WINDOW, "Shopping list - Notes", kids=[pw, by_name, by_id, plain, _El(BUTTON, "Export")])
    monkeypatch.setattr(worker, "_window_facts", lambda hwnd: _facts(H.NOTES))
    monkeypatch.setattr(worker, "_automation", lambda: (SimpleNamespace(UIA_ValueValuePropertyId=30045,
                                                                         UIA_TextPatternId=10014), _Uia(root)))
    out = worker.op_look({"op": "look", "window": H.NOTES["id"], "pid": H.NOTES["pid"], "path": H.NOTES["path"]})
    assert out["ok"] is True, out
    text = json.dumps(out)
    assert SECRET not in text
    assert (pw.value_asked, by_name.value_asked, by_id.value_asked) == (0, 0, 0)
    assert plain.value_asked >= 1
    values = {n["name"]: n.get("value") for n in out["nodes"]}
    assert values["Master password"] == worker.NOT_READ
    assert values["Card number"] == worker.NOT_READ
    assert values["Code"] == worker.NOT_READ
    assert values["Note"] == "milk, eggs"
    assert out["hidden_values"] == 3
    # And the daemon's words for it say the value was not read.
    rendered = desktop_tools.render("Notes", out)
    assert SECRET not in rendered
    assert "their contents were not read" in rendered


def test_a_password_field_whose_name_says_nothing_is_kept_unread_by_its_flag(
    worker: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """35-a review round 5: the password flag (``IsPassword``) on its own. No
    name, automation id or holder here reads as private, so ONLY the flag
    keeps these boxes unread: an unnamed box, a box named "Field 2" and a box
    labelled in another language (nothing on the word list)."""
    unnamed = _El(EDIT, "", value=SECRET + "-1", password=True)
    numbered = _El(EDIT, "Field 2", value=SECRET + "-2", auto_id="txt2", password=True)
    other_tongue = _El(EDIT, "Contrase\u00f1a", value=SECRET + "-3", auto_id="campo", password=True)
    no_flag = _El(EDIT, "Field 3", value="kept-visible", auto_id="txt3")
    root = _El(WINDOW, "Sign up - Notes", kids=[unnamed, numbered, other_tongue, no_flag])
    for el in (unnamed, numbered, other_tongue):
        # The control: without the flag, nothing about the box is private.
        assert sensitive_field(el.CurrentName, el.CurrentAutomationId, False) is False
    monkeypatch.setattr(worker, "_window_facts", lambda hwnd: _facts(H.NOTES))
    monkeypatch.setattr(worker, "_automation", lambda: (SimpleNamespace(UIA_ValueValuePropertyId=30045,
                                                                         UIA_TextPatternId=10014), _Uia(root)))
    out = worker.op_look({"op": "look", "window": H.NOTES["id"], "pid": H.NOTES["pid"], "path": H.NOTES["path"]})
    assert out["ok"] is True, out
    assert SECRET not in json.dumps(out)
    assert (unnamed.value_asked, numbered.value_asked, other_tongue.value_asked) == (0, 0, 0)
    assert no_flag.value_asked >= 1
    by_name = {n["name"]: n for n in out["nodes"]}
    for name in ("", "Field 2", "Contrase\u00f1a"):
        assert by_name[name]["value"] == worker.NOT_READ and by_name[name]["password"] is True
    assert by_name["Field 3"]["value"] == "kept-visible"
    assert out["hidden_values"] == 3


def test_the_password_flag_alone_makes_a_field_private() -> None:
    assert sensitive_field("Field 2", "txt2", True) is True
    assert sensitive_field("", "", True) is True
    assert sensitive_field("Field 2", "txt2", False) is False


GROUP, COMBO, PANE, DOCUMENT = 50026, 50003, 50033, 50030


def test_a_field_inside_a_private_field_is_never_read_either(worker: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """35-a review round 2: a field is judged with what holds it. A box named
    just "Number" in a group named "Card" reads as "Card Number"; an unnamed
    box inside a box named "Account number" (even through a pane) is inside
    a private field. A window's or a document's name is a title, never a
    field's label, so "passwords.txt - Notepad" still has its text read."""
    card_no = _El(EDIT, "Number", value=SECRET + "-a")
    inner = _El(EDIT, "", value=SECRET + "-b")
    deeper = _El(EDIT, "", value=SECRET + "-c")
    account = _El(COMBO, "Account number", kids=[inner, _El(PANE, "", kids=[deeper])])
    house_no = _El(EDIT, "Number", value="42")
    doc = _El(DOCUMENT, "Text editor", value="milk, eggs")
    root = _El(WINDOW, "passwords.txt - Notepad", kids=[
        _El(GROUP, "Card", kids=[card_no]), account, _El(GROUP, "Shipping", kids=[house_no]), doc,
    ])
    monkeypatch.setattr(worker, "_window_facts", lambda hwnd: _facts(H.NOTES))
    monkeypatch.setattr(worker, "_automation", lambda: (SimpleNamespace(UIA_ValueValuePropertyId=30045,
                                                                         UIA_TextPatternId=10014), _Uia(root)))
    out = worker.op_look({"op": "look", "window": H.NOTES["id"], "pid": H.NOTES["pid"], "path": H.NOTES["path"]})
    assert out["ok"] is True, out
    assert SECRET not in json.dumps(out)
    assert (card_no.value_asked, inner.value_asked, deeper.value_asked) == (0, 0, 0)
    assert house_no.value_asked >= 1 and doc.value_asked >= 1
    values = [(n["name"], n.get("value")) for n in out["nodes"]]
    assert ("Number", worker.NOT_READ) in values
    assert ("Number", "42") in values
    assert ("Text editor", "milk, eggs") in values
    # Listed by name only: the private box keeps its name, the boxes inside it
    # are listed with nothing read.
    assert ("Account number", worker.NOT_READ) in values
    assert values.count(("", worker.NOT_READ)) == 3  # the box, the pane and the box in it


@pytest.mark.parametrize(
    ("name", "auto_id", "hidden"),
    [
        ("Password", "", True), ("PIN", "", True), ("Card number", "", True), ("CVV", "", True),
        ("IBAN", "", True), ("Routing number", "", True), ("Account number", "", True),
        ("", "passwordBox", True), ("One-time code", "", True), ("Recovery phrase", "", True),
        ("Seed phrase", "", True), ("API key", "", True), ("Search", "", False), ("Note", "", False),
        ("Pinned items", "", False), ("Shopping list", "", False),
    ],
)
def test_sensitive_field_words(name: str, auto_id: str, hidden: bool) -> None:
    assert sensitive_field(name, auto_id, False) is hidden


#: 35-a review round 5: each guard of the never list, with a window ONLY
#: that guard refuses (a harmless title, an ordinary window class), and the
#: same window with that one fact made ordinary, which nothing refuses: the
#: second half proves no other guard reaches the case.
_NOTES_PATH = r"C:\Programs\Notes\notes.exe"
_OTHER_PATH = r"C:\Programs\Other\other.exe"
SINGLE_GUARD: list[tuple[str, str, dict[str, Any], dict[str, Any], tuple[str, ...]]] = [
    ("by-program-file", "passwords",
     H.window(301, r"C:\Programs\KeePass\KeePass.exe", title="Quarterly notes"), {"path": _OTHER_PATH}, ()),
    ("by-publisher", "passwords",
     H.window(302, r"C:\Programs\Vault\vaultapp.exe", title="Quarterly notes", publisher="AgileBits Inc."),
     {"publisher": "Example Software"}, ()),
    ("by-window-class", "terminals",
     H.window(303, r"C:\Programs\Other\shellhost.exe", title="Quarterly notes", cls="ConsoleWindowClass"),
     {"cls": "AppWindowClass"}, ()),
    ("by-own-name", "passwords",
     H.window(304, r"C:\Programs\Safe\safe.exe", title="Quarterly notes", product="Example Password Manager"),
     {"product": "Example Safe"}, ()),
    ("by-title-in-a-general-host", "credentials",
     H.window(305, r"C:\Windows\explorer.exe", title="Credential Manager"), {"title": "Downloads"}, ()),
    ("iron-jarvis-by-process", "iron_jarvis",
     H.window(306, _NOTES_PATH, title="Quarterly notes", pid=OWN_PID), {"pid": 4242}, ()),
    ("iron-jarvis-by-title", "iron_jarvis",
     H.window(307, r"C:\Programs\node\electron.exe", title="Iron Jarvis - Chat"), {"title": "Another app"}, ()),
    ("unknown-frame-host", "unknown",
     H.window(308, r"C:\Windows\System32\ApplicationFrameHost.exe", title="Quarterly notes"),
     {"path": _OTHER_PATH}, ()),
    ("unknown-unresolved", "unknown",
     H.window(309, r"C:\Programs\Store\storeapp.exe", title="Quarterly notes", unresolved=True),
     {"unresolved": False}, ()),
    ("unknown-no-program-file", "unknown",
     H.window(310, "", title="Quarterly notes"), {"path": _OTHER_PATH}, ()),
    ("yours-by-file-name", "yours",
     H.window(311, _NOTES_PATH, title="Quarterly notes"), {"path": _OTHER_PATH}, ("notes.exe",)),
    ("yours-by-name-without-exe", "yours",
     H.window(312, _NOTES_PATH, title="Quarterly notes"), {"path": _OTHER_PATH}, ("notes",)),
    ("yours-by-full-path", "yours",
     H.window(313, _NOTES_PATH, title="Quarterly notes"), {"path": r"C:\Programs\Other\notes.exe"},
     (r"c:\programs\notes\notes.exe",)),
    ("yours-by-own-name", "yours",
     H.window(314, r"C:\Programs\Book\bk.exe", title="Quarterly notes", product="Tally Book"),
     {"product": "Other Book"}, ("Tally Book",)),
]


@pytest.mark.parametrize(("key", "win", "ordinary", "extra"), [c[1:] for c in SINGLE_GUARD],
                         ids=[c[0] for c in SINGLE_GUARD])
def test_each_never_guard_alone_refuses_its_window(
    key: str, win: dict[str, Any], ordinary: dict[str, Any], extra: tuple[str, ...]
) -> None:
    hit = never_hit(win, extra, {OWN_PID})
    assert hit is not None and hit.key == key, hit
    assert never_hit({**win, **ordinary}, extra, {OWN_PID}) is None


def test_a_check_that_fails_is_a_refusal() -> None:
    class Bad(dict):
        def get(self, *a: Any, **k: Any) -> Any:  # noqa: ANN401
            raise RuntimeError("broken facts")

    # Not empty: an empty mapping is replaced by {} and refused as "no
    # program file" instead (35-a review round 5: this case reaches ONLY the
    # failed-check branch).
    hit = never_hit(Bad({"path": r"C:\Programs\Notes\notes.exe"}))
    assert hit is not None and hit.key == "unknown"
    assert never_hit(H.NOTES) is None
