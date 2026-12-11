"""H-15, a fix release for next leaps 35-b (Jarvis acts in a program's window).

(1) A SAVE BOX IS COMPARED THE WAY THE DISK COMPARES NAMES. ``os.path.normcase``
    (Windows' own lower case) reads the 40 Deseret capital and small letter
    pairs (U+10400 to U+1044F) as one name; the disk's upcase table covers
    only the Basic Multilingual Plane and keeps them apart. ``pathlib``'s
    comparison of Windows paths (``str.lower``) merges even more (the Kelvin
    sign and k, the theta symbol and theta). So ``dialogs.box_key`` (the
    daemon's commit check and the child's recheck) and ``core.pathcase.within``
    (the folder-inside test of ``acting.check_save_path``, ``_folder_refusal``
    and ``tools/base.safe_path``) fold only below U+10000, one letter for one.
(2) A FOLDER ON THIS PC IS NEVER CALLED "ON THE NETWORK". Every chat folder
    35-b refused is still refused, each kind in words that are true for it:
    a share on another computer, this PC reached by a share or a device
    name, a Linux (WSL) folder; and a path Windows gives back in its long
    form has its own words.
(3) THE STOP CONTROL COMES UP WHENEVER JARVIS ACTS. The daemon does nothing
    in a window until the desktop app says the Stop button and key are up
    (``POST /desktop/acting/shown``); with no desktop app (a chat in a plain
    browser tab) nothing is done, in one sentence (``acting.NO_STOP``). The
    desktop app's side is in ``test_leap35b_overlay.py``.
(4) Three promises no test reached: an act answer to a card whose program row
    changed is refused; the Save path check runs off the event loop; every
    act goes through a child started by ``core/procs``.
"""

from __future__ import annotations

import ast
import asyncio
import json
import ntpath
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import iron_jarvis
from iron_jarvis.daemon.app import create_app
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import dialogs as D
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn
from .test_leap35b_save_dialog_scope import _owned_nodes, _setup_owned

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="what Windows and its disk do")
SRC = Path(iron_jarvis.__file__).resolve().parent

#: The 40 Deseret pairs, capital then small (U+10400..U+10427, +0x28).
DESERET = [(chr(c), chr(c + 0x28)) for c in range(0x10400, 0x10428)]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


@pytest.fixture()
def plain(monkeypatch: pytest.MonkeyPatch) -> None:
    """No registry: every type is ordinary."""
    monkeypatch.setattr(acting, "_shell_kind", lambda ext: "")


def _ctx(folder: Any) -> Any:
    return SimpleNamespace(workspace=str(folder), task_scope=None)


# =========================== (1) one letter is one letter, as the disk reads ==


def _merged(lower: Any, codes: range) -> list[tuple[str, str]]:
    """Every pair of code points in ``codes`` that ``lower`` reads as one."""
    by_key: dict[str, list[str]] = {}
    chars = [chr(c) for c in codes if c >= 0x20 and not 0xD800 <= c <= 0xDFFF]
    for i in range(0, len(chars), 4096):
        chunk = chars[i:i + 4096]
        low = lower("".join(chunk))
        keys = list(low) if len(low) == len(chunk) else [lower(ch) for ch in chunk]
        for ch, key in zip(chunk, keys):
            by_key.setdefault(key, []).append(ch)
    return [(g[a], g[b]) for g in by_key.values() if len(g) > 1
            for a in range(len(g)) for b in range(a + 1, len(g))]


def test_every_pair_past_the_bmp_that_windows_lower_case_merges_stays_two_names() -> None:
    # Windows' own lower case is os.path.normcase there; elsewhere ntpath's
    # (str.lower), which merges these and more. Every pair either reads as
    # one is walked: the fold keeps each apart, and still folds the letters
    # of everyday use one for one.
    from iron_jarvis.core import pathcase

    lower = os.path.normcase if sys.platform == "win32" else ntpath.normcase
    pairs = _merged(lower, range(0x10000, 0x110000))
    assert set(DESERET) <= set(pairs), len(pairs)  # at least the 40 Deseret pairs, on every Windows
    for one, other in pairs:
        a = pathcase._fold_with(f"C:\\W{one}rk\\x.pdf", lower)
        b = pathcase._fold_with(f"C:\\W{other}rk\\x.pdf", lower)
        assert a != b, (hex(ord(one)), hex(ord(other)))
        if sys.platform == "win32":
            assert D.box_key(f"C:\\W{one}rk\\x.pdf") != D.box_key(f"C:\\W{other}rk\\x.pdf")
    assert pathcase._fold_with("C:\\WORK\\\u00c9T\u00c9.PDF", lower) == pathcase._fold_with("c:\\work\\\u00e9t\u00e9.pdf", lower)
    assert pathcase._fold_with("C:\\\U00010400\u00c9", lower) == "c:\\\U00010400\u00e9"


@WINDOWS
def test_the_bmp_fold_merges_only_what_the_disk_does_and_the_slash() -> None:
    # Every code point below U+10000: two letters the fold reads as one are
    # one name to Windows' own name comparison (CompareStringOrdinal with
    # ignore case, which uses the file system's upcase table), the forward
    # slash read as a backslash aside.
    import ctypes

    cmp = ctypes.WinDLL("kernel32").CompareStringOrdinal
    cmp.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_bool]
    from iron_jarvis.core import pathcase

    apart = [(a, b) for a, b in _merged(pathcase.fold, range(0x10000))
             if {a, b} != {"/", "\\"} and cmp(a, -1, b, -1, True) != 2]
    assert apart == []


@WINDOWS
def test_the_scan_for_the_files_a_dialog_reaches_misses_no_name_the_disk_reads_as_one() -> None:
    # ``acting._last_part`` finds the file and the files a dialog may add an
    # ending to by ``casefold``: wider than the disk's fold, so it never
    # skips an entry the disk opens by that name (every code point below
    # U+10000; past it the disk folds nothing).
    from iron_jarvis.core import pathcase

    missed = [(a, b) for a, b in _merged(pathcase.fold, range(0x10000))
              if {a, b} != {"/", "\\"} and a.casefold() != b.casefold()]
    assert missed == []


@WINDOWS
def test_a_deseret_sibling_is_kept_apart_by_the_disk_and_refused_by_the_check(
    tmp_path: Path, plain: None
) -> None:
    # A REAL folder: the chat's folder has a Deseret capital in its name, and
    # a sibling differs only by that letter's small form.
    for capital, small in (DESERET[0], DESERET[17], DESERET[39]):
        chat, sibling = tmp_path / f"{capital}ork", tmp_path / f"{small}ork"
        chat.mkdir()
        sibling.mkdir()  # the disk takes both names
        (sibling / "only-here.txt").write_text("x", encoding="utf-8")
        assert not (chat / "only-here.txt").exists() and not os.path.samefile(chat, sibling)
        checked, why = acting.check_save_path(_ctx(chat), str(chat / "x.txt"))
        assert why == "" and checked == str((chat / "x.txt").resolve())
        for as_is in (False, True):
            path, why = acting.check_save_path(_ctx(chat), str(sibling / "x.txt"), as_is=as_is)
            assert path == "" and "is not in it" in why, (as_is, why)
        # The child's comparison: a box changed to the sibling after the check.
        assert D.box_key(str(sibling / "x.txt")) != D.box_key(checked)
        assert D.box_key(str(chat / "x.txt").upper()) != D.box_key(str(sibling / "x.txt"))


#: Look-alike sibling folders the disk keeps apart and pathlib's str.lower
#: reads as one (the folder-inside test before H-15).
PATHLIB_LOOK_ALIKES = [("\u03b8eta", "\u03f4eta"), ("\U00010428ork", "\U00010400ork"),
                       ("\u00dfig", "\u1e9eig"), ("\u03c9hm", "\u2126hm")]


@WINDOWS
@pytest.mark.parametrize(("name", "look_alike"), PATHLIB_LOOK_ALIKES)
def test_a_look_alike_sibling_of_the_chats_folder_is_outside_it(
    tmp_path: Path, plain: None, name: str, look_alike: str
) -> None:
    from iron_jarvis.core import pathcase
    from iron_jarvis.tools import base

    chat, sibling = tmp_path / name, tmp_path / look_alike
    chat.mkdir()
    sibling.mkdir()
    assert not os.path.samefile(chat, sibling)
    assert sibling.resolve() == chat.resolve()  # pathlib reads the two as one
    assert pathcase.within(sibling.resolve(), chat.resolve()) is False
    assert pathcase.within((chat / "a" / "x").resolve(), chat.resolve()) is True
    with pytest.raises(PermissionError, match="escapes the session workspace"):
        base.safe_path(chat, str(sibling / "x.txt"))  # every file tool's door, too
    for as_is in (False, True):
        path, why = acting.check_save_path(_ctx(chat), str(sibling / "x.txt"), as_is=as_is)
        assert path == "", why


def test_every_place_35b_compares_a_path_uses_the_one_fold() -> None:
    # The daemon's commit check, the child's recheck, the folder-inside test
    # and Windows' own reading compare through core.pathcase; no other
    # normcase is left on the acting path.
    for mod in ("desktop/acting.py", "desktop/dialogs.py", "desktop_act_worker.py"):
        text = (SRC / mod).read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "normcase(" not in text.replace("``os.path.normcase``", ""), mod
        assert "is_relative_to(" not in text, mod
    worker = (SRC / "desktop_act_worker.py").read_text(encoding="utf-8")
    assert "return D.box_key(path)" in worker
    # A task's limits (deliverables/scope.py, reached by check_save_path
    # through safe_path's scratch door and refusal_for): every test that LETS
    # a path in (the scratch folder, the write folders, a required file) is
    # the one fold; normcase stays only where it shuts a path out (a
    # read-only folder), where reading more names as one keeps it closed.
    tree = ast.parse((SRC / "deliverables" / "scope.py").read_text(encoding="utf-8"))
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}

    def calls(fn: ast.AST) -> list[str]:
        return [c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", "")
                for c in ast.walk(fn) if isinstance(c, ast.Call)]

    assert "within" in calls(funcs["_inside"]) and "normcase" not in calls(funcs["_inside"])
    assert "_within" not in calls(funcs["in_scratch"]) and "_inside" in calls(funcs["in_scratch"])
    assert "_key" not in calls(funcs["is_deliverable"])
    refusal = funcs["refusal_for"]
    loops = [n for n in ast.walk(refusal) if isinstance(n, ast.For)]
    deny = {id(c) for loop in loops for c in ast.walk(loop) if isinstance(c, ast.Call)}
    lets_in = [c.func.id for c in ast.walk(refusal) if isinstance(c, ast.Call)
               and isinstance(c.func, ast.Name) and id(c) not in deny and c.func.id in ("_within", "_inside")]
    assert lets_in and set(lets_in) == {"_inside"}, lets_in
    assert {c.func.id for loop in loops for c in ast.walk(loop)
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)} >= {"_within"}


def _deseret_siblings(tmp_path: Path, capital: str, small: str, under: str = "s") -> tuple[Path, Path]:
    """A REAL folder whose name has a Deseret capital, and the sibling the
    disk keeps apart, each with a folder ``under`` in it."""
    mine, sibling = tmp_path / f"{capital}x" / under, tmp_path / f"{small}x" / under
    mine.mkdir(parents=True)
    sibling.mkdir(parents=True)
    assert not os.path.samefile(mine, sibling)
    return mine.resolve(), sibling.resolve()


@WINDOWS
def test_a_tasks_limits_let_in_only_the_folder_the_disk_reads_by_that_name(tmp_path: Path) -> None:
    from iron_jarvis.deliverables import scope as S

    for capital, small in (DESERET[0], DESERET[39]):
        base = tmp_path / f"{ord(capital):x}"
        ws = (base / "ws").resolve()
        ws.mkdir(parents=True)
        scratch, near = _deseret_siblings(base, capital, small)
        out, out_near = _deseret_siblings(ws, capital, small, "out")
        for limits_of in ("", "rule-1"):
            scope = S.TaskScope(root=ws, workspace=ws, deliverables=(), write_roots=(out,),
                                scratch=scratch, limits_of=limits_of)
            assert S.refusal_for(scope, "desktop_type", scratch / "f.pdf") == ""
            assert S.refusal_for(scope, "desktop_type", out / "f.pdf") == ""
            assert S.refusal_for(scope, "desktop_type", near / "f.pdf") != ""  # the scratch's sibling
            assert S.refusal_for(scope, "desktop_type", out_near / "f.pdf") != ""  # a write folder's
            with S.using_scope(scope):
                assert S.in_scratch(scratch / "f.pdf") is True
                assert S.in_scratch(near / "f.pdf") is False
        # A required script by that name lets in only that file.
        script = S.TaskScope(root=ws, workspace=ws, deliverables=(S.Deliverable("x", out / "go.py"),),
                             write_roots=(ws,))
        assert S.refusal_for(script, "desktop_type", out / "go.py") == ""
        assert S.refusal_for(script, "desktop_type", out_near / "go.py") != ""
        # A read-only folder still shuts out every name normcase reads as it.
        ro = S.TaskScope(root=ws, workspace=ws, deliverables=(), write_roots=(ws,), read_only=(out,))
        assert S.refusal_for(ro, "desktop_type", out_near / "f.pdf") != ""


@WINDOWS
def test_a_save_box_naming_the_scratch_folders_sibling_is_refused(tmp_path: Path, plain: None) -> None:
    # check_save_path end to end: safe_path's scratch door and refusal_for.
    from iron_jarvis.deliverables import scope as S

    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    scratch, near = _deseret_siblings(tmp_path, *DESERET[5])
    scope = S.TaskScope(root=ws, workspace=ws, deliverables=(), write_roots=(ws,), scratch=scratch)
    ctx = SimpleNamespace(workspace=str(ws), task_scope=scope)
    with S.using_scope(scope):
        path, why = acting.check_save_path(ctx, str(scratch / "f.pdf"))
        assert why == "" and path == str(scratch / "f.pdf")
        for as_is in (False, True):
            path, why = acting.check_save_path(ctx, str(near / "f.pdf"), as_is=as_is)
            assert path == "" and why, (as_is, why)


# ================ (2) each chat folder no path can be used in: true words ==

NETWORK = ["\\\\nas\\share\\clients", "//nas/share/clients", "\\\\?\\UNC\\nas\\share\\clients",
           "\\\\.\\UNC\\nas\\share\\clients", "\\??\\UNC\\nas\\share", "\\\\nas.example.test\\share",
           "\\\\?\\GLOBALROOT\\Device\\Mup\\nas\\share", "\\\\192.0.2.7\\share"]
THIS_PC = ["\\\\localhost\\C$\\work", "\\\\LOCALHOST\\c$\\work", "//localhost/C$/work", "\\\\127.0.0.1\\C$\\work",
           "\\\\127.1.2.3\\share", "\\\\?\\UNC\\localhost\\C$\\work", "\\\\.\\UNC\\127.0.0.1\\C$\\work",
           "\\\\0--1.ipv6-literal.net\\C$\\work", "\\\\thispc\\Users\\me", "\\\\ThisPC.\\share",
           "\\\\?\\C:\\work", "\\\\.\\C:\\work", "\\??\\C:\\work",
           "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\work",
           "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume3\\work",
           "\\\\?\\GLOBALROOT\\Device\\Mup\\;LanmanRedirector\\;Z:0000\\localhost\\C$"]
LINUX = ["\\\\wsl$\\Ubuntu\\home\\me", "\\\\WSL$\\Debian", "\\\\wsl.localhost\\Ubuntu\\home\\me",
         "//wsl.localhost/Ubuntu/home", "\\\\?\\UNC\\wsl$\\Ubuntu\\home", "\\\\?\\UNC\\wsl.localhost\\Ubuntu"]
KINDS = [*((f, "network") for f in NETWORK), *((f, "this_pc") for f in THIS_PC), *((f, "linux") for f in LINUX)]


@pytest.fixture()
def this_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    """This PC is called "ThisPC" (no lookup on the network)."""
    monkeypatch.setattr(acting, "_this_pc_names", lambda: {"localhost", "::1", "0--1.ipv6-literal.net", "thispc"})


def _nothing_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    from iron_jarvis.tools import base

    def opened(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("opened")

    monkeypatch.setattr(base, "safe_path", opened)
    monkeypatch.setattr(acting, "_shell_kind", opened)
    monkeypatch.setattr(Path, "resolve", opened)
    monkeypatch.setattr(acting, "_drive_kind", opened)
    monkeypatch.setattr(acting, "_drive_target", opened)


@pytest.mark.parametrize(("folder", "kind"), KINDS)
def test_every_chat_folder_written_with_two_slashes_is_refused_in_the_words_of_its_kind(
    monkeypatch: pytest.MonkeyPatch, this_pc: None, folder: str, kind: str
) -> None:
    _nothing_opened(monkeypatch)
    words = acting.FOLDER_WORDS[kind].format(folder=str(Path(folder)))
    for text in (str(Path(folder) / "x.pdf"), "C:\\x.pdf", ""):
        for as_is in (False, True):
            assert acting.check_save_path(_ctx(folder), text, as_is=as_is) == ("", words), text
    if kind != "network":
        assert "on the network" not in words and "shared over the network" not in words


@pytest.mark.parametrize(("target", "kind"), [("\\\\nas\\share", "network"), ("", "network"),
                                              ("\\\\localhost\\C$", "this_pc_share"),
                                              ("\\\\ThisPC\\data", "this_pc_share"),
                                              ("\\\\wsl$\\Ubuntu", "linux"),
                                              ("\\\\wsl.localhost\\Ubuntu", "linux")])
def test_a_network_drive_is_judged_by_the_share_it_names(
    monkeypatch: pytest.MonkeyPatch, this_pc: None, target: str, kind: str
) -> None:
    _nothing_opened(monkeypatch)
    monkeypatch.setattr(acting, "_drive_kind", lambda d: "network" if d == "Z:" else "")
    monkeypatch.setattr(acting, "_drive_target", lambda d: target if d == "Z:" else "")
    folder = "Z:\\clients"
    words = acting.FOLDER_WORDS[kind].format(folder=str(Path(folder)))
    for as_is in (False, True):
        assert acting.check_save_path(_ctx(folder), "Z:\\clients\\x.pdf", as_is=as_is) == ("", words)
    _true_for_a_folder_from_a_drive_letter(kind, words)


@pytest.mark.parametrize(("resolved", "kind"), [("\\\\nas\\share\\clients", "network"),
                                                ("\\\\?\\UNC\\nas\\share\\clients", "network"),
                                                ("\\\\localhost\\C$\\work", "this_pc_share"),
                                                ("\\\\ThisPC\\data\\work", "this_pc_share"),
                                                ("\\\\wsl.localhost\\Ubuntu\\home", "linux")])
def test_a_chat_folder_that_leads_to_a_share_is_judged_by_where_it_leads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, this_pc: None, plain: None, resolved: str, kind: str
) -> None:
    from iron_jarvis.tools import base

    ws = tmp_path / "work"
    ws.mkdir()
    real = Path.resolve
    monkeypatch.setattr(acting, "_drive_kind", lambda d: "")
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(resolved) if self == ws else real(self, strict))
    monkeypatch.setattr(base, "safe_path", lambda *a: (_ for _ in ()).throw(AssertionError("opened")))
    words = acting.FOLDER_WORDS[kind].format(folder=str(ws))
    for as_is in (False, True):
        assert acting.check_save_path(_ctx(ws), str(ws / "x.pdf"), as_is=as_is) == ("", words)
    _true_for_a_folder_from_a_drive_letter(kind, words)


def _true_for_a_folder_from_a_drive_letter(kind: str, words: str) -> None:
    """The words for a folder ALREADY written from a drive letter (a network
    drive, a linked folder) never tell the user to write it from a drive
    letter or to choose it again (that gives the same refusal): they say
    where it leads and to choose the folder it leads to."""
    assert "by its drive letter" not in words and "choose the folder again" not in words
    if kind == "this_pc_share":
        assert "leads to a folder on this PC through a share" in words and "the folder it leads to" in words
        assert "on the network" not in words
    if kind == "linux":
        assert "a link that leads to one" in words and "C:\\Work" not in words


def test_this_pcs_name_is_read_from_this_pc() -> None:
    names = acting._this_pc_names()
    assert {"localhost", "::1"} <= names
    if os.environ.get("COMPUTERNAME"):
        assert os.environ["COMPUTERNAME"].casefold() in names


def test_a_folder_from_a_drive_letter_is_judged_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    # A folder written from a drive, also when Windows gives it back in its
    # long form: no folder words (its paths are checked as before).
    monkeypatch.setattr(acting, "_drive_kind", lambda d: "")
    ws = tmp_path / "work"
    ws.mkdir()
    assert acting._folder_kind(ws) == ""
    real = Path.resolve
    monkeypatch.setattr(Path, "resolve",
                        lambda self, strict=False: Path("\\\\?\\C:\\work") if self == ws else real(self, strict))
    assert acting._folder_kind(ws) == ""


@WINDOWS
def test_a_path_windows_gives_back_in_its_long_form_has_its_own_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    from iron_jarvis.tools import base

    ws = tmp_path / "work"
    ws.mkdir()
    real = base.safe_path
    monkeypatch.setattr(base, "safe_path", lambda w, rel: Path("\\\\?\\" + str(real(w, rel))))
    text = str(ws / "x.pdf")
    for as_is in (False, True):
        path, why = acting.check_save_path(_ctx(ws), text, as_is=as_is)
        assert (path, why) == ("", acting.LONG_FORM.format(path=text, other="\\\\?\\" + str(ws.resolve() / "x.pdf")))
        assert "a dot or a space" not in why


@pytest.mark.parametrize("kind", ["network", "this_pc", "this_pc_share", "linux"])
async def test_each_kinds_words_reach_every_door_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain: None, kind: str
) -> None:
    # Through the real desktop_type and desktop_press: the words alone, no
    # tail asking for a path to be typed, and nothing sent to the child.
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "db").mkdir()
    full = str(work / "x.pdf")
    monkeypatch.setattr(acting, "_folder_kind", lambda folder: kind)
    words = acting.FOLDER_WORDS[kind].format(folder=str(work))
    for tool, control, args in (("desktop_type", "42.1.7.1.1", {"text": full}), ("desktop_press", "42.1.7.5", {})):
        act, look, tools = _setup_owned(tmp_path, monkeypatch, nodes=_owned_nodes(full))
        turn = open_chat_turn(H.Answers("allow"), f"turn-h15-{kind}-{tool}")
        try:
            c = H.ctx(work, turn)
            assert (await look.execute({"program": "Notes"}, c)).ok is True
            res = await tools[tool].execute({"program": "Notes", "control": control, **args}, c)
        finally:
            close_chat_turn(turn)
        assert res.ok is False and res.error == words, res.error
        assert act.requests == []


# ============================= (3) no Stop control, no action (the real door) ==

EXPORT = [{"depth": 0, "role": "window", "name": "Invoices - Notes", "enabled": True, "id": "42.1"},
          {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"}]


def _tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bus: Any) -> tuple[Any, Any, dict[str, Any]]:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], [dict(n) for n in EXPORT]))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    return act, look, {t.name: t for t in acting.acting_tools(store, bus)}


async def _press(tmp_path: Path, look: Any, tools: dict[str, Any], turn: str = "turn-h15") -> Any:
    open_chat_turn(H.Answers(), turn)
    try:
        c = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        return await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, c)
    finally:
        close_chat_turn(turn)


async def test_with_no_desktop_app_to_show_the_stop_control_nothing_is_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(acting, "STOP_SHOWN_S", 0.05)
    bus = H.Bus(stop_control=False)  # a chat in a plain browser tab
    act, look, tools = _tools(tmp_path, monkeypatch, bus)
    res = await _press(tmp_path, look, tools)
    assert res.ok is False and res.error == acting.NO_STOP.format(name="Notes"), res.error
    assert res.data["outcome"] == "not_done" and res.data["code"] == "no_stop"
    assert act.requests == []  # the child was never started
    frames = [p for t, p in bus.events if t == acting.EVENT_ACTING]
    assert [p["state"] for p in frames] == ["start", "end"] and frames[1]["outcome"] == "not_done"
    assert acting.running() == [] and acting._SHOWN == {}
    assert _sentences(acting.NO_STOP) == 1  # one sentence says why


def _sentences(text: str) -> int:
    return sum(text.count(end) for end in (". ", "? ", "! ")) + 1


async def test_with_the_stop_control_up_it_acts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    act, look, tools = _tools(tmp_path, monkeypatch, H.Bus())
    res = await _press(tmp_path, look, tools)
    assert res.ok is True, res.error
    assert [r["action"] for r in act.requests] == ["press"]


async def test_the_desktop_apps_word_through_the_route_lets_it_act(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real route: the start frame is answered as desktop/main.js answers
    # it, by POST /desktop/acting/shown, a moment later.
    app = create_app(str(tmp_path / "home"))
    posted: list[Any] = []

    async def say(call_id: str) -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787") as c:
            posted.append((await c.post("/desktop/acting/shown", json={"id": call_id})).json())

    tasks: list[Any] = []

    class _AppBus(H.Bus):
        async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
            await super().publish(type, payload, session_id)
            if type == acting.EVENT_ACTING and (payload or {}).get("state") == "start":
                tasks.append(asyncio.ensure_future(say(str(payload["id"]))))

    act, look, tools = _tools(tmp_path, monkeypatch, _AppBus(stop_control=False))
    res = await _press(tmp_path, look, tools)
    await asyncio.gather(*tasks)
    assert res.ok is True, res.error
    assert posted == [{"ok": True}] and [r["action"] for r in act.requests] == ["press"]
    # A word for an action that is not waiting changes nothing.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787") as c:
        assert (await c.post("/desktop/acting/shown", json={"id": "dact-none"})).json() == {"ok": False}


async def test_a_stop_while_waiting_for_the_stop_control_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = "turn-h15-stop"

    class _StopFirst(H.Bus):
        async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
            await super().publish(type, payload, session_id)
            if (payload or {}).get("state") == "start":
                asyncio.get_running_loop().call_soon(acting.stop, turn)

    bus = _StopFirst(stop_control=False)
    act, look, tools = _tools(tmp_path, monkeypatch, bus)
    res = await _press(tmp_path, look, tools, turn)
    assert res.ok is False and res.data["outcome"] == "stopped" and res.error == acting.STOPPED, res.error
    assert act.requests == []


@pytest.mark.parametrize("word_after", [0.05, None])
async def test_emergency_stop_switched_on_while_waiting_for_the_stop_control_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word_after: "float | None"
) -> None:
    # Emergency stop switched on at the start frame; the desktop app's word
    # that the Stop control is up comes a moment later (or with the frame).
    # The child must never start: Emergency stop is read again after the wait.
    config = SimpleNamespace(autonomy_kill_switch=False)

    class _EmergencyFirst(H.Bus):
        async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
            await super().publish(type, payload, session_id)
            if type == acting.EVENT_ACTING and (payload or {}).get("state") == "start":
                config.autonomy_kill_switch = True
                call_id = str((payload or {})["id"])
                if word_after is None:
                    acting.stop_shown(call_id)
                else:
                    asyncio.get_running_loop().call_later(word_after, acting.stop_shown, call_id)

    bus = _EmergencyFirst(stop_control=False)
    act, look, _ = _tools(tmp_path, monkeypatch, bus)
    tools = {t.name: t for t in acting.acting_tools(look.programs, bus, config=config)}
    res = await _press(tmp_path, look, tools)
    assert res.ok is False and res.error == acting.EMERGENCY, res.error
    assert res.data["outcome"] == "not_done"
    assert act.requests == []  # the child was never started
    frames = [p for t, p in bus.events if t == acting.EVENT_ACTING]
    assert [p["state"] for p in frames] == ["start", "end"] and frames[1]["outcome"] == "not_done"


def test_the_phone_may_not_say_the_stop_control_is_up() -> None:
    from iron_jarvis.phone import allowed, census

    assert ("POST", "/desktop/acting/shown") not in census.ALLOWED
    assert any(r.pattern.match("/desktop/acting/shown") for r in allowed.REFUSED)


# ==================== (4a) an act answer to a card whose row changed meanwhile ==


@pytest.mark.parametrize("change", ["publisher", "name", "access", "act_asked"])
def test_an_act_answer_to_a_card_whose_program_row_changed_is_refused(tmp_path: Path, change: str) -> None:
    from iron_jarvis.desktop.programs import DesktopApp
    from sqlmodel import Session

    store = H.store(tmp_path)
    path = H.NOTES["path"]
    asked = store.answer(path, name="Notes", publisher="Example Software", access="read", expect=None)
    with Session(store._engine) as db:
        rec = db.get(DesktopApp, asked["program_path"])
        if change == "publisher":
            rec.publisher = "Another Publisher"
        elif change == "name":
            rec.name = "Notes Helper"
        elif change == "access":
            rec.access = "act"
        else:
            rec.act_asked = True
        db.add(rec)
        db.commit()
    now = store.get(path)
    assert store.answer_act(path, allow=True, expect=asked) is None
    assert store.get(path) == now  # nothing written


def test_an_act_answer_to_an_unchanged_row_is_written(tmp_path: Path) -> None:
    store = H.store(tmp_path)
    asked = store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    wrote = store.answer_act(H.NOTES["path"], allow=True, expect=asked)
    assert wrote is not None and wrote["access"] == "act" and wrote["act_asked"] is True


async def test_a_card_answered_after_the_programs_publisher_changed_acts_on_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Through the real door: while the act card is open, the row the card
    # was shown about changes (same file, another publisher's program).
    from iron_jarvis.desktop.programs import DesktopApp
    from sqlmodel import Session

    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], [dict(n) for n in EXPORT]))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}

    class _ChangeWhileOpen(H.Answers):
        async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
            with Session(store._engine) as db:
                rec = db.get(DesktopApp, store.get(H.NOTES["path"])["program_path"])
                rec.publisher = "Another Publisher"
                db.add(rec)
                db.commit()
            return await super().__call__(req, ctx, name=name, args=args)

    turn = open_chat_turn(_ChangeWhileOpen("allow"), "turn-h15-card")
    try:
        c = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and res.error == acting.CHANGED_MEANWHILE.format(name="Notes"), res.error
    assert act.requests == [] and store.get(H.NOTES["path"])["access"] == "read"


# ======================= (4b) the Save path check runs off the event loop ==


@pytest.mark.parametrize("door", ["typing", "a commit", "after its card", "the child's answer"])
async def test_the_save_path_check_runs_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain: None, door: str
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    full = str(work / "x.pdf")
    loop_thread = threading.get_ident()
    seen: list[tuple[int, bool]] = []
    real = acting.check_save_path

    def check(ctx: Any, raw: str, *, as_is: bool = False) -> tuple[str, str]:
        seen.append((threading.get_ident(), as_is))
        return real(ctx, raw, as_is=as_is)

    monkeypatch.setattr(acting, "check_save_path", check)
    if door == "the child's answer":
        monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], [dict(n) for n in EXPORT]))
        act = H.FakeAct({"ok": False, "code": "check_path", "path": full}, {"ok": True})
        monkeypatch.setattr(desktop_client, "act", act)
        store = H.store(tmp_path)
        store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
        store.switch(H.NOTES["path"], "act")
        look = desktop_tools.DesktopLookTool(store, H.Bus())
        tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
        call = ("desktop_press", {"control": "Export"})
    else:
        (tmp_path / "db").mkdir()
        act, look, tools = _setup_owned(tmp_path, monkeypatch, nodes=_owned_nodes(full))
        call = {"typing": ("desktop_type", {"control": "42.1.7.1.1", "text": full}),
                "a commit": ("desktop_press", {"control": "42.1.7.5"}),
                "after its card": ("desktop_key", {"control": "42.1.7.1.1", "key": "Enter"})}[door]
    turn = open_chat_turn(H.Answers("allow", "allow"))
    try:
        c = H.ctx(work, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[call[0]].execute({"program": "Notes", **call[1]}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    want = {"typing": [False], "a commit": [True], "after its card": [True, True], "the child's answer": [True]}[door]
    assert [as_is for _t, as_is in seen] == want
    assert all(t != loop_thread for t, _as_is in seen), "the check ran on the event loop"


# ========== (4c) every act goes through ONE child started by core/procs ==

_RECORDER = r"""
import asyncio, json, sys
from iron_jarvis.core import procs
from iron_jarvis.desktop import client
sys.platform = "win32"  # act's own gate: what follows is what it does on Windows
started = []

class Result:
    timed_out = False
    stdout = json.dumps({"ok": True}).encode()

async def run_async(argv, **kw):
    started.append({"argv": list(argv), "input": json.loads(kw["input"].decode())})
    return Result()

procs.run_async = run_async
before = set(sys.modules)
out = asyncio.run(client.act({"op": "act", "action": "press"}))
new = sorted(m for m in set(sys.modules) - before
             if m.split(".")[0] in ("comtypes", "uiautomation", "pywinauto", "win32gui", "win32api")
             or m.endswith(("desktop_act_worker", "desktop_worker")))
print(json.dumps({"out": out, "started": started, "new": new,
                  "loaded": sorted(m for m in sys.modules if m.endswith(("desktop_act_worker", "desktop_worker"))
                                   or m.split(".")[0] == "comtypes")}))
"""


def test_an_act_starts_exactly_one_child_through_procs_and_loads_no_ui_automation() -> None:
    # A fresh interpreter, so nothing another test imported hides an import.
    env = {k: v for k, v in os.environ.items() if k != desktop_client.OFF_ENV}
    for name in os.environ:
        if name.startswith(("IJ_", "IRONJARVIS_")) and name != "IRONJARVIS_HOME":
            env.pop(name, None)
    proc = subprocess.run(  # noqa: S603 — this test's own interpreter on its own text
        [sys.executable, "-c", _RECORDER], capture_output=True, text=True, timeout=120, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    run = json.loads(proc.stdout.strip().splitlines()[-1])
    assert run["out"] == {"ok": True}
    assert [s["argv"][1:] for s in run["started"]] == [["-m", "iron_jarvis.desktop_act_worker"]]
    assert run["started"][0]["input"] == {"op": "act", "action": "press"}
    assert run["new"] == [] and run["loaded"] == []


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    pkg = ".".join(path.relative_to(SRC.parent).with_suffix("").parts[:-1])
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = pkg.split(".")[: len(pkg.split(".")) - node.level + 1]
                base = ".".join([*parts, base] if base else parts)
            out.add(base)
            out.update(f"{base}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("__import__", "import_module"):
            out.update(a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_module":
            out.update(a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return out


def test_no_daemon_module_imports_the_acting_child() -> None:
    # Only the child itself and the hidden command that starts it as its own
    # process (daemon/cli.py, ``ironjarvis.exe desktop-act-worker``) name it.
    allowed = {SRC / "desktop_act_worker.py", SRC / "daemon" / "cli.py"}
    hits = sorted(str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
                  if p not in allowed and any(m.endswith("desktop_act_worker") for m in _imports(p)))
    assert hits == []
    cli = (SRC / "daemon" / "cli.py").read_text(encoding="utf-8")
    assert "from ..desktop_act_worker import main as desktop_act_main" in cli
    client_src = (SRC / "desktop" / "client.py").read_text(encoding="utf-8")
    assert "desktop_act_worker" in client_src and "procs.run_async(" in client_src


def test_the_this_pc_and_no_stop_words_are_true_in_the_cases_review_2_named() -> None:
    """Review 2's notes: a ``\\\\?\\Volume{...}`` folder may have no drive letter,
    and the Stop control may come up too late although the app is open."""
    assert "by the folder it is mounted in" in acting.THIS_PC_FOLDER
    no_stop = acting.NO_STOP.format(name="Notes")
    assert "did not come up in time" in no_stop
    assert "make sure the Iron Jarvis app is open" in no_stop
    assert "so open the Iron Jarvis app" not in no_stop
