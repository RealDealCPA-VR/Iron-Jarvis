"""Next leaps 35-b, review round 8: a path typed into a file dialog is the file
it names, BY WHAT WINDOWS AND THE DIALOG DO, not by a list of endings
(``acting.check_save_path``, ``acting._not_as_named``).

One test per way Windows' shell, or the dialog itself, turns accepted text
into another place, each built for real in ``tmp_path`` (a real
``.library-ms`` file, a real ``NAME.{GUID}`` folder, a real ``desktop.ini``,
a real ``.zip`` used as a folder, a real link out and back in):

(a) every folder on the way exists as a folder: never a file a dialog reads
    as a folder, never missing, and never a link that leaves the chat's
    folder on the way (``safe_path`` sees only where the path ends);
(b) no name, anywhere on the way, ends in a dot and braces (a shell
    junction);
(c) no folder from the chat's folder down holds a ``desktop.ini``;
(d) the file's type is not a pointer: the floor of endings on every PC, and
    THIS PC's registry read at check time (through the seam
    ``acting._shell_kind``; the real registry for ``.lnk`` on Windows), a
    failed read refusing every type not plainly ordinary;
(e) no ``" * ? < > |``, no ``%`` and no control character once the outer
    quotes are gone (a dialog reads quotes as a list of files);
(f) a file the path names that is already there is an ordinary file (not a
    folder, not a link), and so is every file a dialog may reach by adding
    an ending to a name (``report`` -> ``report.txt``);
(h) no character older programs on this PC read as another (Windows' "best
    fit", through the seam ``acting._ansi_reads``).

Each is refused before anything is typed, and again when Save is pressed
(the box's text is checked on the files as they are THEN). The words for a
key refused near a part of a window Jarvis could not read are in
``test_leap35b_key_lands.py``.
"""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis import desktop_act_worker as A
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn
from .test_leap35b_save_dialog_scope import _child, _owned_nodes, _setup_owned

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="what Windows itself does")
GUID = "450D8FBA-AD25-11D0-98A8-0800361B1103"

NOT_A_FOLDER = "not a folder:"
LEAVES = "which is outside this chat's folder"
JUNCTION = "a name ending in a dot and braces"
CUSTOMISED = "which holds a desktop.ini file"
SHORTCUT = "goes through a shortcut"
FILE_FOLDER = "Windows opens as a folder"
TYPE_UNREAD = "could not read what Windows does with"
NOT_A_FILE = "is already there on this PC as"
MAY_ADD = "may add an ending"
CHARACTER = "which no Windows file name holds"
PERCENT = "has a percent sign (%)"
OLDER = "which older programs on this PC read as"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    (tmp_path / "work" / "sub").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    return tmp_path / "work"


@pytest.fixture()
def plain(monkeypatch: pytest.MonkeyPatch) -> None:
    """No registry: every type is ordinary unless a test says otherwise."""
    monkeypatch.setattr(acting, "_shell_kind", lambda ext: "")


def _ctx(ws: Path) -> Any:
    return SimpleNamespace(workspace=str(ws), task_scope=None)


def _check(ws: Path, *names: str) -> tuple[str, str]:
    return acting.check_save_path(_ctx(ws), str(ws.joinpath(*names)))


def _link(target: Path, link: Path) -> None:
    """A folder link: a junction on Windows (no rights needed), else a
    symbolic link."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link)


def _library(path: Path, where: Path) -> None:
    """A real library file whose save location is ``where``."""
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<libraryDescription xmlns="http://schemas.microsoft.com/windows/2009/library">\n'
        "  <searchConnectorDescriptionList><searchConnectorDescription>\n"
        "    <isDefaultSaveLocation>true</isDefaultSaveLocation>\n"
        f"    <simpleLocation><url>{where}</url></simpleLocation>\n"
        "  </searchConnectorDescription></searchConnectorDescriptionList>\n"
        "</libraryDescription>\n",
        encoding="utf-8",
    )


# ============================================ (a) the folders on the way ==


@pytest.mark.parametrize("name", ["lib.library-ms", "s.search-ms", "c.searchConnector-ms", "a.zip", "b.cab",
                                  "later.anything"])
def test_a_file_used_as_a_folder_is_refused(ws: Path, plain: None, name: str) -> None:
    # A file the shell shows as a folder (a library, a saved search, a .zip
    # or .cab file, and any handler a later Windows adds): refused because it
    # is a FILE, whatever its ending says.
    if name.endswith(".zip"):
        with zipfile.ZipFile(ws / name, "w") as z:
            z.writestr("inside.txt", "x")
    elif name.endswith("-ms"):
        _library(ws / name, ws.parent / "elsewhere")
    else:
        (ws / name).write_bytes(b"MSCF")
    path, why = _check(ws, name, "x.pdf")
    assert path == "" and NOT_A_FOLDER in why and "which is a file" in why, why


def test_a_folder_that_is_not_there_is_refused(ws: Path, plain: None) -> None:
    path, why = _check(ws, "new", "x.pdf")
    assert path == "" and NOT_A_FOLDER in why and "not on this PC" in why, why
    (ws / "new").mkdir()  # the control: made first, then it is a folder like any other
    assert _check(ws, "new", "x.pdf") == (str((ws / "new" / "x.pdf").resolve()), "")


def test_a_link_out_of_the_folder_and_back_in_is_refused(ws: Path, plain: None) -> None:
    # safe_path sees only where the path ENDS (inside); the way passes
    # through a place outside the chat's folder, where a dialog would read
    # that place's folders (and their desktop.ini) on the way.
    (ws / "m").mkdir()
    _link(ws.parent / "elsewhere", ws / "j")
    _link(ws / "m", ws.parent / "elsewhere" / "k")
    path, why = _check(ws, "j", "k", "x.pdf")
    assert path == "" and LEAVES in why and "(j)" not in why and " j, " in why, why
    # The control: a link that stays inside is followed, and the folder it
    # leads to is what is typed.
    _link(ws / "m", ws / "inner")
    assert _check(ws, "inner", "x.pdf") == (str((ws / "m" / "x.pdf").resolve()), "")


def test_a_link_out_of_the_folder_that_ends_outside_is_safe_paths(ws: Path, plain: None) -> None:
    # What safe_path already does: a link whose path ENDS outside the folder
    # is refused as outside it, before this check.
    _link(ws.parent / "elsewhere", ws / "out")
    path, why = _check(ws, "out", "x.pdf")
    assert path == "" and "is not in it" in why, why


def test_a_dot_dot_above_the_folder_on_the_way_is_refused(ws: Path, plain: None) -> None:
    text = str(ws) + os.sep + ".." + os.sep + "elsewhere" + os.sep + ".." + os.sep + ws.name + os.sep + "x.pdf"
    path, why = acting.check_save_path(_ctx(ws), text)
    assert path == "" and LEAVES in why, why
    # A .. that stays inside is folded, and the folded path is typed.
    assert _check(ws, "sub", "..", "x.pdf") == (str((ws / "x.pdf").resolve()), "")


# ================================== (b) a name ending in a dot and braces ==


@pytest.mark.parametrize("name", [
    f"docs.{{{GUID}}}/secret.pdf",                 # a real folder, shown by the shell as Documents
    f"docs.{{{GUID.lower()}}}/secret.pdf",         # any case
    f"docs.{{{GUID}}}. /secret.pdf",               # the dots and spaces Windows drops
    f"sub/report.pdf.{{{GUID}}}",                   # as the file itself
    "sub/x.{anything at all}/y.pdf",               # whatever is between the braces
])
def test_a_name_ending_in_a_dot_and_braces_is_refused(ws: Path, plain: None, name: str) -> None:
    (ws / f"docs.{{{GUID}}}").mkdir()
    path, why = _check(ws, *name.split("/"))
    assert path == "" and JUNCTION in why, why


def test_braces_inside_a_name_are_a_name_like_any_other(ws: Path, plain: None) -> None:
    assert _check(ws, "notes {draft}.pdf")[1] == ""
    assert _check(ws, "notes.{draft} final.pdf")[1] == ""


# ============================================== (c) a customised folder ==


@pytest.mark.parametrize("ini", [
    f"[.ShellClassInfo]\nCLSID2={{{GUID}}}\n",   # a folder shown as another place, no target.lnk
    "[.ShellClassInfo]\nIconResource=x.ico,0\n",  # any desktop.ini at all
    "",
])
def test_a_folder_holding_desktop_ini_is_refused(ws: Path, plain: None, ini: str) -> None:
    (ws / "sub" / "desktop.ini").write_text(ini, encoding="utf-8")
    path, why = _check(ws, "sub", "x.pdf")
    assert path == "" and CUSTOMISED in why and "(sub)" not in why and " sub, " in why, why
    (ws / "sub" / "desktop.ini").unlink()  # the control: the same folder without it
    assert _check(ws, "sub", "x.pdf")[1] == ""


def test_the_chats_folder_itself_holding_desktop_ini_is_refused(ws: Path, plain: None) -> None:
    (ws / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    path, why = _check(ws, "x.pdf")
    assert path == "" and CUSTOMISED in why, why


def test_a_desktop_ini_above_the_chats_folder_is_the_users_choice_of_folder(ws: Path, plain: None) -> None:
    # Windows customises folders above many a chat's folder itself
    # (C:\Users, a user's Documents): not checked.
    (ws.parent / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    assert _check(ws, "x.pdf")[1] == ""


# ==================================================== (d) the file's type ==


@pytest.mark.parametrize("name", ["x.lnk", "x.url", "x.pif", "x.website", "x.appref-ms", "X.WEBSITE. ",
                                  "x.appref-ms/y.pdf"])
def test_the_floor_of_shortcut_endings_is_refused_on_every_pc(ws: Path, plain: None, name: str) -> None:
    path, why = _check(ws, *name.split("/"))
    assert path == "" and SHORTCUT in why, why


@pytest.mark.parametrize(("ext", "kind", "words"), [
    (".foo", "pointer", SHORTCUT),
    (".bar", "folder", FILE_FOLDER),
    (".baz", "unread", TYPE_UNREAD),
    (".pdf", "unread", ""),   # a plainly ordinary type: a failed read does not refuse it
    (".qux", "", ""),
])
def test_the_registry_says_what_a_type_is(ws: Path, monkeypatch: pytest.MonkeyPatch, ext: str, kind: str,
                                          words: str) -> None:
    asked: list[str] = []

    def shell_kind(e: str) -> str:
        asked.append(e)
        return kind if e == ext else ""

    monkeypatch.setattr(acting, "_shell_kind", shell_kind)
    path, why = _check(ws, "x" + ext)
    if words:
        assert path == "" and words in why, why
    else:
        assert why == "" and path == str((ws / ("x" + ext)).resolve())
    assert ext in asked  # read at check time, every time


class _Key:
    def __init__(self, path: str) -> None:
        self.path = path

    def __enter__(self) -> "_Key":
        return self

    def __exit__(self, *_a: Any) -> bool:
        return False


class _Registry:
    """A registry the test writes, ``{key path: {value name: value}}``, read
    as ``winreg`` reads one; a path in ``denied`` cannot be opened."""

    HKEY_CLASSES_ROOT = "HKCR"
    HKEY_CURRENT_USER = "HKCU"

    def __init__(self, keys: dict[str, dict[str, str]], denied: tuple[str, ...] = ()) -> None:
        self.keys = {k.casefold(): v for k, v in keys.items()}
        self.denied = {d.casefold() for d in denied}
        self.opened: list[str] = []

    def OpenKey(self, key: Any, sub: str) -> _Key:  # noqa: N802 — winreg's name
        path = (key if isinstance(key, str) else key.path) + "\\" + sub
        self.opened.append(path)
        if path.casefold() in self.denied:
            raise PermissionError(path)
        if path.casefold() not in self.keys:
            raise FileNotFoundError(path)
        return _Key(path)

    def QueryValueEx(self, key: _Key, name: str) -> tuple[str, int]:  # noqa: N802
        values = self.keys[key.path.casefold()]
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    def CloseKey(self, _key: Any) -> None:  # noqa: N802
        pass


USER_CHOICE = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\{ext}\\UserChoice"


@pytest.mark.parametrize(("ext", "keys", "kind"), [
    (".a", {"HKCR\\.a": {"": "A.Class"}, "HKCR\\A.Class": {"IsShortcut": ""}}, "pointer"),
    (".b", {"HKCR\\.b": {"": "B.Class"}, "HKCR\\B.Class": {"NeverShowExt": ""}}, "pointer"),
    (".c", {"HKCR\\.c": {"IsShortcut": ""}}, "pointer"),                        # on the extension's own key
    (".d", {"HKCR\\.d": {"": "D.Class"}, "HKCR\\D.Class": {}, "HKCR\\D.Class\\ShellFolder": {}}, "folder"),
    (".e", {"HKCR\\.e": {"": "E.Class"}, "HKCR\\E.Class": {}, "HKCR\\E.Class\\CLSID": {"": "{E}"},
            "HKCR\\CLSID\\{E}\\ShellFolder": {}}, "folder"),                      # a .zip, a library
    (".f", {USER_CHOICE.format(ext=".f"): {"ProgId": "F.Chosen"}, "HKCR\\F.Chosen": {"IsShortcut": ""}},
     "pointer"),                                                                  # the user's own choice
    (".g", {"HKCR\\.g": {"": "G.Class"}, "HKCR\\G.Class": {}, "HKCR\\G.Class\\CLSID": {"": "{G}"}}, ""),
    (".h", {}, ""),                                                               # no class at all
])
def test_the_registry_reader_finds_each_kind(ext: str, keys: dict[str, dict[str, str]], kind: str) -> None:
    reg = _Registry(keys)
    assert acting._shell_kind(ext, reg) == kind
    assert len(reg.opened) <= 10  # bounded: no listing, a few keys


@pytest.mark.parametrize("denied", ["HKCR\\.i", "HKCR\\I.Class", USER_CHOICE.format(ext=".i")])
def test_the_registry_reader_says_unread_when_a_read_fails(denied: str) -> None:
    reg = _Registry({"HKCR\\.i": {"": "I.Class"}, "HKCR\\I.Class": {}}, denied=(denied,))
    assert acting._shell_kind(".i", reg) == "unread"


@WINDOWS
def test_the_real_registry_says_a_shortcut_is_a_pointer() -> None:
    assert acting._shell_kind(".lnk") == "pointer"
    assert acting._shell_kind(".library-ms") == "folder"
    assert acting._shell_kind(".zip") == "folder"
    assert acting._shell_kind(".no-such-type-here") == ""


@WINDOWS
def test_a_registry_read_that_fails_refuses_all_but_plain_types(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    def denied(*_a: Any, **_k: Any) -> Any:
        raise PermissionError("access denied")

    monkeypatch.setattr(winreg, "OpenKey", denied)
    assert acting._shell_kind(".lnk") == "unread"
    path, why = _check(ws, "x.abc")
    assert path == "" and TYPE_UNREAD in why, why
    assert _check(ws, "x.pdf")[1] == ""


# ====================================================== (e) the characters ==


@pytest.mark.parametrize("name", [
    'x "{elsewhere}b.pdf" y',   # a second, quoted path: a dialog reads quotes as a list of files
    'x".pdf', "x*.pdf", "x?.pdf", "x<.pdf", "x>.pdf", "x|.pdf",
    "a\tb.pdf", "a\nb.pdf", "a\x7fb.pdf",
])
def test_a_character_no_file_name_holds_is_refused(ws: Path, plain: None, name: str) -> None:
    other = str(ws.parent / "elsewhere") + os.sep
    path, why = acting.check_save_path(_ctx(ws), str(ws) + os.sep + name.format(elsewhere=other))
    assert path == "" and CHARACTER in why, why


def test_only_one_pair_of_outer_quotes_is_taken_off(ws: Path, plain: None) -> None:
    inside = str((ws / "x.pdf").resolve())
    assert acting.check_save_path(_ctx(ws), f'  "{ws / "x.pdf"}"  ') == (inside, "")
    # One quote is not a pair: it stays, at the end refused as a character,
    # at the start as no full path.
    path, why = acting.check_save_path(_ctx(ws), f'{ws / "x.pdf"}"')
    assert path == "" and CHARACTER in why, why
    path, why = acting.check_save_path(_ctx(ws), f'"{ws / "x.pdf"}')
    assert path == "" and "needs the FULL path" in why, why
    # Two pairs: the inner pair is part of the text.
    path, why = acting.check_save_path(_ctx(ws), f'""{ws / "x.pdf"}""')
    assert path == "", why


@pytest.mark.parametrize("name", ["50% off.pdf", "%TEMP%", "x%.pdf"])
def test_any_percent_sign_is_refused(ws: Path, plain: None, name: str) -> None:
    path, why = _check(ws, name)
    assert path == "" and PERCENT in why, why


def test_spaces_inside_a_name_are_kept_as_written(ws: Path, plain: None) -> None:
    # Two spaces are not one: the check reads the name the box holds.
    assert _check(ws, "a  b.pdf") == (str(ws.resolve() / "a  b.pdf"), "")


def test_the_child_compares_the_box_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    # The box holds another file than the one checked (two spaces, not one):
    # Save is not pressed. Its outer quotes are no part of it.
    box, save, facts = _child(monkeypatch, "C:\\Work\\a  b.pdf")
    req = {"action": "press", "element": {"id": "7.1.2", "name": "Save", "role": "button"},
           "dialog": {"checked": "C:\\Work\\a b.pdf"}}
    out = A._act(dict(req), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and save.calls == []
    box.value = '"C:\\Work\\a b.pdf"'
    assert A._act(dict(req), facts, A.Act()) == {"ok": True} and save.calls == ["invoke"]


# =================================== (f) a file that is there, and an ending ==


def test_a_folder_where_the_file_should_be_is_refused(ws: Path, plain: None) -> None:
    (ws / "report.pdf").mkdir()
    path, why = _check(ws, "report.pdf")
    assert path == "" and NOT_A_FILE in why and "as a folder" in why, why


def test_a_link_where_the_file_should_be_is_refused(ws: Path, plain: None) -> None:
    (ws / "real.pdf").write_text("x", encoding="utf-8")
    try:
        os.symlink(ws / "real.pdf", ws / "alias.pdf")
    except OSError:
        pytest.skip("this account cannot make a symbolic link")
    path, why = _check(ws, "alias.pdf")
    assert path == "" and NOT_A_FILE in why and "a link to another place" in why, why
    assert _check(ws, "real.pdf")[1] == ""  # the control: the file itself


class _Entry:
    """A folder entry as ``os.scandir`` gives it on Windows (its reparse tag
    read from the folder listing)."""

    def __init__(self, tag: int, path: Path) -> None:
        self.name = path.name
        self.path = str(path)
        self.tag = tag

    def stat(self, follow_symlinks: bool = True) -> Any:
        import stat

        return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_file_attributes=0x400 if self.tag else 0,
                               st_reparse_tag=self.tag)

    def is_symlink(self) -> bool:
        return False

    def is_junction(self) -> bool:
        return False


@pytest.mark.parametrize(("tag", "kept"), [
    (0, True),                 # no reparse point
    (0x9000001A, True),        # a cloud file (OneDrive): the file where it is
    (0x9000701A, True),        # a cloud file, another provider's number
    (0x80000013, True),        # deduplicated
    (0x80000017, True),        # compressed (WOF)
    (0x8000001B, False),       # an app alias that runs another program
    (0xC0000004, False),       # a file kept somewhere else (HSM)
    (0x12345678, False),       # any tag not known to keep the file where it is
])
def test_a_reparse_point_is_refused_unless_it_keeps_the_file_where_it_is(
    ws: Path, tag: int, kept: bool
) -> None:
    (ws / "report.pdf").write_text("x", encoding="utf-8")  # one name: its own
    why = acting._entry_refusal(_Entry(tag, ws / "report.pdf"), str(ws / "report.pdf"), True)
    assert (why == "") is kept, why
    if not kept:
        assert NOT_A_FILE in why and "a link to another place" in why, why


@pytest.mark.parametrize(("make", "what"), [
    ("dir", "as a folder"),
    ("lnk", "as a shortcut"),
    ("hard", "(a hard link)"),
])
def test_a_file_a_dialog_may_add_an_ending_to_reach_is_checked(ws: Path, plain: None, make: str,
                                                                what: str) -> None:
    # A dialog adds the program's ending to a name without one (or with one
    # Windows does not know): "report" may become "report.txt".
    if make == "dir":
        (ws / "report.txt").mkdir()
    elif make == "lnk":
        (ws / "report.lnk").write_bytes(b"L")
    else:
        outside = ws.parent / "elsewhere" / "kept.txt"
        outside.write_text("kept", encoding="utf-8")
        os.link(outside, ws / "report.txt")
    path, why = _check(ws, "report")
    assert path == "" and MAY_ADD in why and what in why, why


def test_an_ordinary_file_a_dialog_may_reach_is_fine(ws: Path, plain: None) -> None:
    (ws / "report.txt").write_text("mine", encoding="utf-8")
    (ws / "reports.txt").mkdir()  # another name, not this one with an ending
    assert _check(ws, "report") == (str((ws / "report").resolve()), "")


def test_a_folder_too_big_to_read_whole_is_refused(ws: Path, plain: None, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(5):
        (ws / f"f{i}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(acting, "SCAN_MAX", 3)
    path, why = _check(ws, "report.pdf")
    assert path == "" and "could not read the folder" in why, why


# ============================================ (h) what older programs read ==


def test_a_character_older_programs_read_as_another_is_refused(ws: Path, plain: None,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acting, "_ansi_reads", lambda ch: "\\" if ch == "\uff3c" else "")
    name = "x\uff3c..\uff3c..\uff3celsewhere\uff3cy.pdf"
    path, why = _check(ws, name)
    assert path == "" and OLDER in why and '"\\"' in why, why
    monkeypatch.setattr(acting, "_ansi_reads", lambda ch: "")  # the control: read as itself
    assert _check(ws, name)[1] == ""


@WINDOWS
def test_this_pcs_code_page_is_what_is_read(ws: Path, plain: None) -> None:
    if "\uff3c".encode("mbcs", "replace") != b"\\":
        pytest.skip("this PC's code page reads a full-width backslash as itself or not at all")
    path, why = _check(ws, "x\uff3cy.pdf")
    assert path == "" and OLDER in why, why
    assert _check(ws, "\u4e2d.pdf")[1] == ""  # read as no character at all ("?"): a name no file has


# ======================================== through the tools, and at Save ==


async def _type(db_dir: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> tuple[Any, Any, Any]:
    act, look, tools = _setup_owned(db_dir, monkeypatch)
    answers = H.Answers("allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_type"].execute({"program": "Notes", "control": "42.1.7.1.1", "text": text}, c)
    finally:
        close_chat_turn(turn)
    return res, act, answers


@pytest.fixture()
def db_dir(tmp_path: Path) -> Path:
    (tmp_path / "db").mkdir()
    (tmp_path / "work").mkdir()
    (tmp_path / "elsewhere").mkdir()
    return tmp_path


async def test_a_library_on_the_way_is_refused_before_anything_is_typed(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    _library(db_dir / "work" / "lib.library-ms", db_dir / "elsewhere")
    res, act, answers = await _type(db_dir, monkeypatch, str(db_dir / "work" / "lib.library-ms" / "x.txt"))
    assert res.ok is False and NOT_A_FOLDER in res.error and "Nothing was typed" in res.error, res.error
    assert res.data["code"] == "outside" and answers.asked == [] and act.requests == []


async def test_a_quoted_second_path_is_refused_before_anything_is_typed(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    text = f'{db_dir / "work" / "x"} "{db_dir / "elsewhere" / "b.txt"}" y'
    res, act, answers = await _type(db_dir, monkeypatch, text)
    assert res.ok is False and CHARACTER in res.error and "Nothing was typed" in res.error, res.error
    assert res.data["code"] == "outside" and answers.asked == [] and act.requests == []


async def _press_save(db_dir: Path, monkeypatch: pytest.MonkeyPatch, box: str) -> tuple[Any, Any, Any]:
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=_owned_nodes(box))
    answers = H.Answers("allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "42.1.7.5"}, c)
    finally:
        close_chat_turn(turn)
    return res, act, answers


async def test_save_with_a_junction_name_in_the_box_is_refused_before_any_card(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    (db_dir / "work" / f"docs.{{{GUID}}}").mkdir()
    res, act, answers = await _press_save(db_dir, monkeypatch, str(db_dir / "work" / f"docs.{{{GUID}}}" / "s.pdf"))
    assert res.ok is False and JUNCTION in res.error and "was not pressed" in res.error, res.error
    assert answers.asked == [] and act.requests == []


async def test_save_is_checked_on_the_files_as_they_are_then(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    # The path was fine when typed; a desktop.ini written after it makes the
    # Save refused: the commit check reads the folders again.
    (db_dir / "work" / "sub").mkdir()
    want = db_dir / "work" / "sub" / "x.pdf"
    act, look, tools = _setup_owned(db_dir, monkeypatch)
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        typed = await tools["desktop_type"].execute(
            {"program": "Notes", "control": "42.1.7.1.1", "text": str(want)}, c)
        assert typed.ok is True, typed.error
        (db_dir / "work" / "sub" / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "42.1.7.5"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and CUSTOMISED in res.error and "was not pressed" in res.error, res.error
    assert [r["action"] for r in act.requests] == ["set_value"]  # Save never reached the child


class _WritesWhileOpen(H.Answers):
    """A card for a key that, while it is open, has a desktop.ini written
    into the folder the box's path goes through."""

    def __init__(self, ini: Path, *answers: Any) -> None:
        super().__init__(*answers)
        self.ini = ini

    async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        if name == "desktop_key":
            self.ini.write_text("[.ShellClassInfo]\n", encoding="utf-8")
        return await super().__call__(req, ctx, name=name, args=args)


async def test_a_commit_is_checked_again_after_its_card(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    # Enter in the file name box asks first; the folder changed while the
    # card was open: the box's path is checked again after it.
    (db_dir / "work" / "sub").mkdir()
    want = db_dir / "work" / "sub" / "x.pdf"
    act, look, tools = _setup_owned(db_dir, monkeypatch)
    answers = _WritesWhileOpen(db_dir / "work" / "sub" / "desktop.ini", "allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        typed = await tools["desktop_type"].execute(
            {"program": "Notes", "control": "42.1.7.1.1", "text": str(want)}, c)
        assert typed.ok is True, typed.error
        res = await tools["desktop_key"].execute({"program": "Notes", "control": "42.1.7.1.1", "key": "Enter"}, c)
    finally:
        close_chat_turn(turn)
    assert [a["name"] for a in answers.asked] == ["desktop_key"]  # the card was asked, and allowed
    assert res.ok is False and CUSTOMISED in res.error and "was not pressed" in res.error, res.error
    assert [r["action"] for r in act.requests] == ["set_value"]  # the key never reached the child
