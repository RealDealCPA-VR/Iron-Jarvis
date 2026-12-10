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

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis import desktop_act_worker as A
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn
from .test_leap35b_save_dialog_scope import _child, _owned_child, _owned_nodes, _setup_owned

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
FULL_PATH = "needs the FULL path"
OUTSIDE = "is not in it"
NOT_CHECKED = "so a Save or Open dialog given that text may use another place"
AS_WRITTEN = "which is not the file the path names"
STREAM = "has a colon (:) after the drive"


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
#: Where Windows 11 24H2 and later keep the user's current choice (round 9).
USER_CHOICE_LATEST = ("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\{ext}"
                      "\\UserChoiceLatest\\ProgId")


@pytest.mark.parametrize(("ext", "keys", "kind"), [
    (".a", {"HKCR\\.a": {"": "A.Class"}, "HKCR\\A.Class": {"IsShortcut": ""}}, "pointer"),
    (".b", {"HKCR\\.b": {"": "B.Class"}, "HKCR\\B.Class": {"NeverShowExt": ""}}, "pointer"),
    (".c", {"HKCR\\.c": {"IsShortcut": ""}}, "pointer"),                        # on the extension's own key
    (".d", {"HKCR\\.d": {"": "D.Class"}, "HKCR\\D.Class": {}, "HKCR\\D.Class\\ShellFolder": {}}, "folder"),
    (".e", {"HKCR\\.e": {"": "E.Class"}, "HKCR\\E.Class": {}, "HKCR\\E.Class\\CLSID": {"": "{E}"},
            "HKCR\\CLSID\\{E}\\ShellFolder": {}}, "folder"),                      # a .zip, a library
    (".f", {USER_CHOICE.format(ext=".f"): {"ProgId": "F.Chosen"}, "HKCR\\F.Chosen": {"IsShortcut": ""}},
     "pointer"),                                                                  # the user's own choice
    (".j", {USER_CHOICE_LATEST.format(ext=".j"): {"ProgId": "J.Chosen"}, "HKCR\\J.Chosen": {"IsShortcut": ""}},
     "pointer"),                                                                  # where 24H2 keeps it
    (".g", {"HKCR\\.g": {"": "G.Class"}, "HKCR\\G.Class": {}, "HKCR\\G.Class\\CLSID": {"": "{G}"}}, ""),
    (".h", {}, ""),                                                               # no class at all
])
def test_the_registry_reader_finds_each_kind(ext: str, keys: dict[str, dict[str, str]], kind: str) -> None:
    reg = _Registry(keys)
    assert acting._shell_kind(ext, reg) == kind
    assert len(reg.opened) <= 15  # bounded: no listing, three keys for the type and four per class


def test_the_registry_reader_opens_at_most_fifteen_keys() -> None:
    # Three classes, each with a CLSID and none a folder or a pointer: every
    # key the reader may open is opened, and that is the bound.
    keys = {"HKCR\\.k": {"": "K.One"}, USER_CHOICE.format(ext=".k"): {"ProgId": "K.Two"},
            USER_CHOICE_LATEST.format(ext=".k"): {"ProgId": "K.Three"}}
    for name in ("K.One", "K.Two", "K.Three"):
        keys[f"HKCR\\{name}"] = {}
        keys[f"HKCR\\{name}\\CLSID"] = {"": "{" + name + "}"}
    reg = _Registry(keys)
    assert acting._shell_kind(".k", reg) == ""
    assert len(reg.opened) == 15, reg.opened


@pytest.mark.parametrize("denied", ["HKCR\\.i", "HKCR\\I.Class", USER_CHOICE.format(ext=".i"),
                                    USER_CHOICE_LATEST.format(ext=".i")])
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


async def _press_save(db_dir: Path, monkeypatch: pytest.MonkeyPatch, box: str,
                      now: "str | None" = None) -> tuple[Any, Any, Any]:
    """Save pressed (the commit button, through the real ``desktop_press``)
    with the look reading ``box`` in the file name box; ``now``: what the
    box holds when the child acts (its ``check_path`` answer), then done."""
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=_owned_nodes(box))
    if now is not None:
        act.answers = [{"ok": False, "code": "check_path", "path": now}, {"ok": True}]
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


# ============== (b) through a link: as written and as resolved (round 9) ==
#
# Jarvis types the RESOLVED path, and a commit hands the dialog the text AS
# WRITTEN, so the names are read on both (``acting._not_as_named``): only the
# resolved path holds the name when a link inside the chat's folder leads to
# a folder named so (the model can make both); only the text holds it when
# the link itself is named so.

LINKED = [(f"docs.{{{GUID}}}", JUNCTION), ("docs.lnk", SHORTCUT)]


@pytest.mark.parametrize(("name", "words"), LINKED)
def test_a_link_to_a_folder_so_named_is_refused_by_the_names_as_resolved(
    ws: Path, plain: None, name: str, words: str
) -> None:
    (ws / name).mkdir()
    _link(ws / name, ws / "plain")
    text = str(ws / "plain" / "secret.pdf")
    assert acting._part_refusal(text, list(Path(text).parts[1:])) == ""  # nothing as written
    for as_is in (False, True):
        path, why = acting.check_save_path(_ctx(ws), text, as_is=as_is)
        assert path == "" and words in why and f"({name})" in why, (as_is, why)


@pytest.mark.parametrize(("name", "words"), LINKED)
def test_a_link_so_named_to_an_ordinary_folder_is_refused_by_the_names_as_written(
    ws: Path, plain: None, name: str, words: str
) -> None:
    (ws / "m").mkdir()
    _link(ws / "m", ws / name)
    text = str(ws / name / "secret.pdf")
    assert acting._part_refusal(text, list(Path(text).resolve().parts[1:])) == ""  # nothing as resolved
    for as_is in (False, True):
        path, why = acting.check_save_path(_ctx(ws), text, as_is=as_is)
        assert path == "" and words in why and f"({name})" in why, (as_is, why)


@pytest.mark.parametrize(("name", "words"), LINKED)
@pytest.mark.parametrize("where", ["typed", "saved", "saved_now"])
async def test_a_link_to_a_folder_so_named_is_refused_before_typing_and_at_save(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, name: str, words: str, where: str
) -> None:
    work = db_dir / "work"
    (work / name).mkdir()
    _link(work / name, work / "plain")
    text = str(work / "plain" / "secret.pdf")
    if where == "typed":
        res, act, answers = await _type(db_dir, monkeypatch, text)
    elif where == "saved":
        res, act, answers = await _press_save(db_dir, monkeypatch, text)
    else:  # the look read an ordinary path; the box holds the link's when the child acts
        res, act, answers = await _press_save(db_dir, monkeypatch, str(work / "x.pdf"), now=text)
    tail = "Nothing was typed" if where == "typed" else "was not pressed"
    assert res.ok is False and words in res.error and tail in res.error, res.error
    # Nothing typed and nothing committed: the child never got a path.
    assert [r["dialog"]["checked"] for r in act.requests] == ([""] if where == "saved_now" else [])


# ===== (e) and (h) through a link: the path Jarvis types is read too (round 9) ==
#
# The text's characters are read before anything is opened; Jarvis types the
# RESOLVED path, so its characters are read as well: a link inside the chat's
# folder to a folder whose name holds a percent sign (a dialog replaces
# %NAME% with a folder of this PC), or a character older programs read as
# another, would put it in the box.

THROUGH_A_LINK = [("50% off", PERCENT), ("x＼y", OLDER)]


@pytest.mark.parametrize(("name", "words"), THROUGH_A_LINK)
async def test_a_link_to_a_folder_named_with_a_character_a_dialog_reads_otherwise_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, name: str, words: str
) -> None:
    monkeypatch.setattr(acting, "_ansi_reads", lambda ch: "\\" if ch == "＼" else "")
    work = db_dir / "work"
    (work / name).mkdir()
    _link(work / name, work / "plain")
    text = str(work / "plain" / "x.pdf")
    assert acting._odd_character(text) == ""  # nothing as written
    for as_is in (False, True):
        path, why = acting.check_save_path(_ctx(work), text, as_is=as_is)
        assert path == "" and words in why, (as_is, why)
    res, act, _answers = await _type(db_dir, monkeypatch, text)
    assert res.ok is False and words in res.error and "Nothing was typed" in res.error, res.error
    assert act.requests == []


# ================ (g) the text the dialog uses IS the path checked (round 9) ==
#
# A commit hands the dialog the box's TEXT, so no step between that text and
# the path the check judges may change it: no scratch folder read as the
# chat's folder (``core.model_cwd.remap``), no drive filled in, no link,
# short name or dot Windows drops on the way (``check_save_path``: the drive
# rule, the scratch folder rule, ``as_is``). Each member through the real
# ``desktop_press``: the box read holding it (refused before the child is
# asked), and the box holding it when the child acts (refused at the second
# check). The child is given, as ``checked``, only ever the path checked.


def _scratch_folder(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The model's own scratch folder (``core.model_cwd``), under a temp
    folder of the test's own."""
    temp = db_dir / "temp"
    (temp / "ironjarvis-claude-cwd").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return temp / "ironjarvis-claude-cwd"


def _short(path: Path) -> str:
    import ctypes

    buf = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024)  # type: ignore[attr-defined]
    return buf.value


NOT_ONE_PLACE = [
    "a scratch folder", "no drive letter", "a slash, no drive letter", "a drive, no backslash",
    "another computer", "a long-path prefix", "a device prefix", "an object prefix", "a home folder",
    "a linked folder", "a short name", "a dot Windows drops",
]
ON_WINDOWS_ONLY = {"a slash, no drive letter", "a drive, no backslash", "a short name", "a dot Windows drops"}


def _not_one_place(kind: str, db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """The box's text for member ``kind``, and the words it is refused with."""
    work = db_dir / "work"
    full = str(work / "x.pdf")
    drive, rest = os.path.splitdrive(full)
    if kind == "a scratch folder":   # remap: the chat's folder to the check, the scratch folder to a dialog
        return str(_scratch_folder(db_dir, monkeypatch) / "x.pdf"), OUTSIDE
    if kind == "no drive letter":    # Python calls it absolute; a dialog reads it on ITS current drive
        return rest.replace("/", "\\"), FULL_PATH
    if kind == "a slash, no drive letter":
        return rest.replace("\\", "/"), FULL_PATH
    if kind == "a drive, no backslash":  # that drive's current folder
        return drive + "x.pdf", FULL_PATH
    if kind == "another computer":   # refused by its text: nothing is opened
        return "\\\\localhost\\" + full.replace(":", "$", 1).lstrip("/\\"), FULL_PATH
    if kind == "a long-path prefix":
        return "\\\\?\\" + full, FULL_PATH
    if kind == "a device prefix":
        return "\\\\.\\" + full, FULL_PATH
    if kind == "an object prefix":
        return "\\??\\" + full, FULL_PATH
    if kind == "a home folder":      # nothing expands ~: a name alone
        return "~\\x.pdf", FULL_PATH
    if kind == "a linked folder":    # a link inside the chat's folder: the text is not the path checked
        (work / "m").mkdir()
        _link(work / "m", work / "inner")
        return str(work / "inner" / "x.pdf"), NOT_CHECKED
    if kind == "a short name":
        near = work / "inside with a long name"
        near.mkdir()
        short = _short(near)
        if short in ("", str(near)):
            pytest.skip("this drive keeps no short names")
        return short + "\\x.pdf", NOT_CHECKED
    if kind == "a dot Windows drops":  # the file is there: resolved to it, the text keeps the dot
        (work / "x.pdf").write_text("x", encoding="utf-8")
        return full + ".", NOT_CHECKED
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", NOT_ONE_PLACE)
@pytest.mark.parametrize("when", ["read", "now"])
async def test_a_commit_of_text_that_is_not_the_path_checked_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, kind: str, when: str
) -> None:
    if kind in ON_WINDOWS_ONLY and sys.platform != "win32":
        pytest.skip("what Windows itself does")
    text, words = _not_one_place(kind, db_dir, monkeypatch)
    if when == "read":  # the box read holding it: refused before the child is asked
        res, act, _answers = await _press_save(db_dir, monkeypatch, text)
    else:  # read holding an ordinary path; holding this when the child acts
        res, act, _answers = await _press_save(db_dir, monkeypatch, str(db_dir / "work" / "x.pdf"), now=text)
    assert res.ok is False and words in res.error and "was not pressed" in res.error, (text, res.error)
    # The child was never given a path to commit on.
    assert [r["dialog"]["checked"] for r in act.requests] == ([] if when == "read" else [""])


ONE_PLACE = ["forward slashes", "another letter case", "a .. that stays inside", "outer quotes and spaces"]


@pytest.mark.parametrize("kind", ONE_PLACE)
async def test_a_commit_of_the_path_checked_spelled_another_way_is_done_on_the_path_checked(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, kind: str
) -> None:
    # What dialogs.box_key folds names no other place: the commit is done,
    # and the child is given the path checked, never the text.
    work = db_dir / "work"
    full = str(work / "x.pdf")
    if kind == "forward slashes":
        text = full.replace("\\", "/")
    elif kind == "another letter case":
        if sys.platform != "win32":
            pytest.skip("Windows' folders ignore the letter case")
        text = str(work).upper() + "\\x.pdf"
    elif kind == "a .. that stays inside":
        (work / "sub").mkdir()
        text = str(work / "sub" / ".." / "x.pdf")
    else:
        text = f'  "{full}" '
    res, act, _answers = await _press_save(db_dir, monkeypatch, text, now=text)
    assert res.ok is True, res.error
    checked = [r["dialog"]["checked"] for r in act.requests]
    assert checked[0] == "" and checked[1].casefold() == str((work / "x.pdf").resolve()).casefold(), checked
    assert acting.D.box_key(text) == acting.D.box_key(checked[1])  # what the child compares, equal


async def test_a_path_with_no_drive_letter_or_in_the_scratch_folder_is_refused_before_typing(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    # Jarvis would type the path checked; the text names another place, so
    # it is refused, not silently moved (round 9).
    rest = os.path.splitdrive(str(db_dir / "work" / "x.pdf"))[1].replace("/", "\\")
    res, act, _answers = await _type(db_dir, monkeypatch, rest)
    assert res.ok is False and FULL_PATH in res.error and "Nothing was typed" in res.error, res.error
    assert act.requests == []
    scratch = str(_scratch_folder(db_dir, monkeypatch) / "x.pdf")
    res, act, _answers = await _type(db_dir, monkeypatch, scratch)
    assert res.ok is False and OUTSIDE in res.error and "Nothing was typed" in res.error, res.error
    assert act.requests == []


@pytest.mark.parametrize("when", ["read", "now"])
async def test_a_commit_of_a_path_outside_the_chats_folder_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, when: str
) -> None:
    # safe_path's end, at a commit: a plain path in a folder that exists
    # outside the chat's folder, which no other clause refuses (round 9).
    text = str(db_dir / "elsewhere" / "x.pdf")
    if when == "read":
        res, act, _answers = await _press_save(db_dir, monkeypatch, text)
    else:
        res, act, _answers = await _press_save(db_dir, monkeypatch, str(db_dir / "work" / "x.pdf"), now=text)
    assert res.ok is False and OUTSIDE in res.error and "was not pressed" in res.error, res.error
    assert [r["dialog"]["checked"] for r in act.requests] == ([] if when == "read" else [""])


@WINDOWS
def test_a_checked_path_windows_gives_back_with_a_long_path_prefix_is_refused(
    ws: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    # resolve() may give a long path back with \\?\ in front. The path Jarvis
    # types, and hands the child as checked, never starts with two
    # backslashes: it is refused (its own words since H-15, LONG_FORM),
    # never typed (round 9).
    from iron_jarvis.tools import base

    real = base.safe_path
    monkeypatch.setattr(base, "safe_path", lambda w, rel: Path("\\\\?\\" + str(real(w, rel))))
    for as_is in (False, True):
        path, why = acting.check_save_path(_ctx(ws), str(ws / "x.pdf"), as_is=as_is)
        assert path == "" and "a long form that starts with two backslashes" in why, (as_is, why)


# ===================== every check, at a commit (round 9: each half named) ==
#
# Each clause of (a)-(f) runs before a path is typed (the tests above call
# check_save_path as the typing step does) AND on the box's text at a commit:
# one member per clause, through the real desktop_press, refused before the
# child is asked.

AT_A_COMMIT = [
    "a: a file used as a folder", "a: a file used as a folder, then ..", "a: a folder not there",
    "a: out and back in", "b: a name ending in a dot and braces", "b: a shortcut ending on the way",
    "c: a customised folder", "c: a customised folder passed with ..", "d: a shortcut ending",
    "d: a type the registry marks a pointer", "d: a type the registry opens as a folder",
    "d: a type whose entry could not be read", "e: a character", "e: a control character",
    "e: a percent sign", "h: a character older programs read as another", "f: a folder where the file is",
    "f: a hard link", "f: an ending a dialog may add", "f: a folder too big to read", "a device name",
    "a stream",
]


def _at_a_commit(clause: str, db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    work = db_dir / "work"
    ini = "[.ShellClassInfo]\n"
    if clause == "a: a file used as a folder":
        with zipfile.ZipFile(work / "a.zip", "w") as z:
            z.writestr("inside.txt", "x")
        return str(work / "a.zip" / "x.pdf"), NOT_A_FOLDER
    if clause == "a: a file used as a folder, then ..":  # the folders AS WRITTEN: .. folds it away
        (work / "b.cab").write_bytes(b"MSCF")
        return str(work / "b.cab" / ".." / "x.pdf"), NOT_A_FOLDER
    if clause == "a: a folder not there":
        return str(work / "new" / "x.pdf"), NOT_A_FOLDER
    if clause == "a: out and back in":
        (work / "m").mkdir()
        _link(db_dir / "elsewhere", work / "j")
        _link(work / "m", db_dir / "elsewhere" / "k")
        return str(work / "j" / "k" / "x.pdf"), LEAVES
    if clause == "b: a name ending in a dot and braces":
        (work / f"docs.{{{GUID}}}").mkdir()
        return str(work / f"docs.{{{GUID}}}" / "s.pdf"), JUNCTION
    if clause == "b: a shortcut ending on the way":
        (work / "x.appref-ms").mkdir()
        return str(work / "x.appref-ms" / "y.pdf"), SHORTCUT
    if clause == "c: a customised folder":
        (work / "sub").mkdir()
        (work / "sub" / "desktop.ini").write_text(ini, encoding="utf-8")
        return str(work / "sub" / "x.pdf"), CUSTOMISED
    if clause == "c: a customised folder passed with ..":  # the folders AS WRITTEN
        (work / "sub").mkdir()
        (work / "sub" / "desktop.ini").write_text(ini, encoding="utf-8")
        return str(work / "sub" / ".." / "x.pdf"), CUSTOMISED
    if clause == "d: a shortcut ending":
        return str(work / "x.website"), SHORTCUT
    if clause.startswith("d: a type"):
        kinds = {"pointer": (".foo", SHORTCUT), "folder": (".bar", FILE_FOLDER), "read": (".baz", TYPE_UNREAD)}
        kind = next(k for k in kinds if k in clause)
        ext, words = kinds[kind]
        said = "unread" if kind == "read" else kind
        monkeypatch.setattr(acting, "_shell_kind", lambda e: said if e == ext else "")
        return str(work / ("x" + ext)), words
    if clause == "e: a character":
        return str(work / "x*.pdf"), CHARACTER
    if clause == "e: a control character":
        return str(work / "a\tb.pdf"), CHARACTER
    if clause == "e: a percent sign":
        return str(work / "50% off.pdf"), PERCENT
    if clause == "h: a character older programs read as another":
        monkeypatch.setattr(acting, "_ansi_reads", lambda ch: "\\" if ch == "\uff3c" else "")
        return str(work / "x\uff3cy.pdf"), OLDER
    if clause == "f: a folder where the file is":
        (work / "report.pdf").mkdir()
        return str(work / "report.pdf"), NOT_A_FILE
    if clause == "f: a hard link":
        outside = db_dir / "elsewhere" / "kept.txt"
        outside.write_text("kept", encoding="utf-8")
        os.link(outside, work / "kept.txt")
        return str(work / "kept.txt"), "(a hard link)"
    if clause == "f: an ending a dialog may add":
        (work / "report.txt").mkdir()
        return str(work / "report"), MAY_ADD
    if clause == "f: a folder too big to read":
        for i in range(5):
            (work / f"f{i}.txt").write_text("x", encoding="utf-8")
        monkeypatch.setattr(acting, "SCAN_MAX", 3)
        return str(work / "report.pdf"), "could not read the folder"
    if clause == "a device name":
        return str(work / "NUL"), AS_WRITTEN
    if clause == "a stream":
        return str(work / "x.pdf:hidden"), STREAM
    raise AssertionError(clause)


@pytest.mark.parametrize("clause", AT_A_COMMIT)
async def test_every_check_holds_at_a_commit(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, clause: str
) -> None:
    if clause in ("a device name", "a stream") and sys.platform != "win32":
        pytest.skip("what Windows itself does")
    text, words = _at_a_commit(clause, db_dir, monkeypatch)
    res, act, answers = await _press_save(db_dir, monkeypatch, text)
    assert res.ok is False and words in res.error and "was not pressed" in res.error, (clause, res.error)
    assert answers.asked == [] and act.requests == []


def test_the_text_alone_is_refused_before_anything_is_opened(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The drive, the characters, the names as written, a stream and the
    # scratch folder are read from the text: nothing is resolved or opened
    # for them (safe_path is where opening begins).
    from iron_jarvis.tools import base

    def opened(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("opened")

    monkeypatch.setattr(base, "safe_path", opened)
    monkeypatch.setattr(acting, "_shell_kind", opened)
    temp = ws.parent / "temp"
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    members = [
        (os.path.splitdrive(str(ws / "x.pdf"))[1].replace("/", "\\"), FULL_PATH),
        (str(ws / f"docs.{{{GUID}}}" / "x.pdf"), JUNCTION),
        (str(ws / "x.lnk" / "y.pdf"), SHORTCUT),
        (str(ws / "x?.pdf"), CHARACTER),
        (str(ws / "50% off.pdf"), PERCENT),
        (str(temp / "ironjarvis-claude-cwd" / "x.pdf"), OUTSIDE),
    ]
    if sys.platform == "win32":
        members.append((str(ws / "x.pdf:hidden"), STREAM))
    for text, words in members:
        for as_is in (False, True):
            path, why = acting.check_save_path(_ctx(ws), text, as_is=as_is)
            assert path == "" and words in why, (text, why)


# ========== a half that the other implies through check_save_path (round 9) ==
#
# On Windows each folder AS WRITTEN is read the way Windows reads it, and a
# folder's resolution is a folder, so through check_save_path the written
# halves of (a) and (c) imply the resolved ones. Those, and the two names of
# (d) and (f), are pinned on the functions themselves, given a resolved path
# that differs from the text, as safe_path can give one.


def test_the_folders_as_resolved_are_read_too(ws: Path, plain: None) -> None:
    text = str(ws / "sub" / "x.pdf")
    base = ws.resolve()
    (ws / "a.zip").write_bytes(b"PK")
    why = acting._folder_refusal(text, (ws / "a.zip").resolve() / "x.pdf", base)
    assert NOT_A_FOLDER in why, why
    (ws / "custom").mkdir()
    (ws / "custom" / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    why = acting._folder_refusal(text, (ws / "custom").resolve() / "x.pdf", base)
    assert CUSTOMISED in why, why
    assert acting._folder_refusal(text, (ws / "sub").resolve() / "x.pdf", base) == ""  # the control


@pytest.mark.parametrize("half", ["as written", "as resolved"])
def test_the_files_type_and_entry_are_read_by_both_names(ws: Path, monkeypatch: pytest.MonkeyPatch,
                                                         half: str) -> None:
    monkeypatch.setattr(acting, "_shell_kind", lambda ext: "pointer" if ext == ".foo" else "")
    bad, good = ws / "x.foo", ws / "x.pdf"
    text, target = (bad, good) if half == "as written" else (good, bad)
    why = acting._last_part(str(text), target)
    assert SHORTCUT in why and "(x.foo)" in why, why
    (ws / "y.pdf").mkdir()  # (f): a folder under one of the two names
    bad, good = ws / "y.pdf", ws / "z.pdf"
    text, target = (bad, good) if half == "as written" else (good, bad)
    why = acting._last_part(str(text), target)
    assert NOT_A_FILE in why and "as a folder" in why, why


# ============= one letter is one letter: the box as Windows compares names ==
#
# Review round 10: ``dialogs.box_key`` (the daemon's ``as_is`` and the child's
# ``recheck``) folded with ``str.casefold``, which reads one letter as two
# (``ß`` as ``ss``, a ligature as its letters) or as another (the Kelvin sign
# as ``k``). A box changed after the check to a look-alike SIBLING folder then
# passed the child's comparison, and Save was pressed outside the chat's
# folder. It now folds as Windows itself compares names
# (``os.path.normcase``).

#: (a name, another name, whether Windows reads the two as ONE name). What
#: Windows does with each is read on a real folder by
#: ``test_box_key_reads_two_names_as_one_exactly_when_windows_does``.
LOOK_ALIKES = [
    ("stra\u00dfe", "strasse", False),          # the sharp s: casefold gives "ss"
    ("cla\u00df", "CLASS", False),
    ("\ufb01le", "file", False),                 # a ligature: casefold gives its two letters
    ("\ufb02ow", "flow", False),
    ("\u212aelvin", "kelvin", False),            # the Kelvin sign: casefold gives k
    ("\u2126hm", "\u03c9hm", False),             # the Ohm sign: casefold gives the Greek omega
    ("\u212bngstrom", "\u00e5ngstrom", False),   # the Angstrom sign: casefold gives the a with a ring
    ("\u017fet", "set", False),                  # the long s: casefold gives s
    ("\u0131t", "it", False),                    # the Turkish dotless i: Windows keeps it apart from i
    ("\u0131t", "IT", False),                    # ... and from I
    ("\u0130t", "it", False),                    # the Turkish capital I with a dot: apart from i
    ("\uff21b", "Ab", False),                    # a full-width letter: Windows keeps it apart from A
    ("\uff41b", "\uff21B", True),                # ... and reads it as one with its own capital
    ("report", "REPORT", True),                  # another letter case: one name
    ("\u00e9t\u00e9", "\u00c9T\u00c9", True),
    # H-15: past U+10000 the disk folds no case (its upcase table stops at
    # U+FFFF), while Windows' own lower case reads these Deseret pairs as one.
    ("\U00010400ork", "\U00010428ork", False),
    ("\U00010427x", "\U0001044fx", False),
]
SIBLINGS = [(other, one) for one, other, same in LOOK_ALIKES if not same]


@WINDOWS
@pytest.mark.parametrize(("one", "other", "same"), LOOK_ALIKES)
def test_box_key_reads_two_names_as_one_exactly_when_windows_does(
    tmp_path: Path, one: str, other: str, same: bool
) -> None:
    (tmp_path / one).mkdir()
    on_disk = (tmp_path / other).exists() and os.path.samefile(tmp_path / one, tmp_path / other)
    assert on_disk is same, (one, other)  # what Windows itself does with the two names
    keys = acting.D.box_key(str(tmp_path / one / "x.pdf")) == acting.D.box_key(str(tmp_path / other / "x.pdf"))
    assert keys is same, (one, other)


@pytest.mark.parametrize(("checked", "now"), SIBLINGS)
def test_the_child_presses_nothing_while_the_box_names_a_look_alike_folder(
    monkeypatch: pytest.MonkeyPatch, checked: str, now: str
) -> None:
    box, save, facts = _child(monkeypatch, f"C:\\Work\\{now}\\report.pdf")
    dialog = {"checked": f"C:\\Work\\{checked}\\report.pdf"}
    press = {"action": "press", "element": {"id": "7.1.2", "name": "Save", "role": "button"}, "dialog": dialog}
    out = A._act(dict(press), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and save.calls == [], out
    enter = {"action": "key", "key": "Enter", "element": {"id": "7.1.1.1", "name": "File name:", "role": "edit"},
             "dialog": dialog}
    out = A._act(dict(enter), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path", out
    box.value = dialog["checked"]  # the control: the box holds the path checked
    assert A._act(dict(press), facts, A.Act()) == {"ok": True} and save.calls == ["invoke"]


@pytest.mark.parametrize(("checked", "now"), [*SIBLINGS, ("class", "class")])
async def test_save_is_not_pressed_when_the_box_turns_to_a_look_alike_folder_after_the_check(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, checked: str, now: str
) -> None:
    # Through the real desktop_press AND the shipped acting child: the chat's
    # folder is ``checked``; once the daemon has checked the box, the user or
    # the program changes it to the same file in the look-alike folder beside
    # it, outside the chat's folder.
    folder = db_dir / checked
    folder.mkdir(exist_ok=True)
    if now != checked:
        (db_dir / now).mkdir()
    full = str(folder / "x.pdf")
    _act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=_owned_nodes(full))
    els, _sent, facts = _owned_child(monkeypatch, full)
    asked: list[dict[str, Any]] = []

    async def child(request: dict[str, Any], timeout: float = 0.0) -> dict[str, Any]:
        asked.append(json.loads(json.dumps(request)))
        done = str((request.get("dialog") or {}).get("checked") or "")
        if done:  # the daemon checked it: now the box changes
            els["box"].value = str(Path(done).parent.parent / now / Path(done).name)
        return A._act(dict(request), facts, A.Act())

    monkeypatch.setattr(desktop_client, "act", child)
    turn = open_chat_turn(H.Answers("allow"))
    try:
        c = H.ctx(folder, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "42.1.7.5"}, c)
    finally:
        close_chat_turn(turn)
    assert [r["dialog"]["checked"] for r in asked] == ["", str(Path(full).resolve())]
    if now == checked:  # the control: the box still holds the path checked
        assert res.ok is True and els["save"].calls == ["invoke"], res.error
        return
    assert res.ok is False and res.error == acting.SAVE_UNCHECKED and els["save"].calls == [], res.error


# ================== a chat whose folder is on the network: its own words ==
#
# Review round 10: a chat whose folder is a share (``\\server\share``), a
# drive mapped to one, or a link to one had every path refused with words
# that asked for a drive letter or gave a reason that was not the real one.
# It still fails closed, in words of its own (``acting.ON_THE_NETWORK``),
# before anything is opened: no computer is connected to.

# H-15: a share on THIS PC (``\\localhost\C$``) has its own words now
# (``test_leap35b_h15.py``).
SHARES = ["\\\\nas\\share\\clients", "//nas/share/clients", "\\\\?\\UNC\\nas\\share\\clients"]


def _nothing_opened(monkeypatch: pytest.MonkeyPatch, *, drive: bool = True) -> None:
    from iron_jarvis.tools import base

    def opened(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("opened")

    monkeypatch.setattr(base, "safe_path", opened)
    monkeypatch.setattr(acting, "_shell_kind", opened)
    monkeypatch.setattr(Path, "resolve", opened)
    if drive:
        monkeypatch.setattr(acting, "_drive_kind", opened)


def _network_words(folder: Any) -> str:
    return acting.ON_THE_NETWORK.format(folder=str(Path(folder)))


@pytest.mark.parametrize("folder", SHARES)
def test_a_chat_whose_folder_is_a_share_has_every_path_refused_in_its_own_words(
    monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    _nothing_opened(monkeypatch)
    for text in (str(Path(folder) / "x.pdf"), "C:\\x.pdf", ""):
        for as_is in (False, True):
            path, why = acting.check_save_path(SimpleNamespace(workspace=folder, task_scope=None), text, as_is=as_is)
            assert (path, why) == ("", _network_words(folder)), (text, why)
            assert "drive letter" not in why and "Windows reads" not in why


def test_a_chat_on_a_network_drive_has_every_path_refused_in_its_own_words(monkeypatch: pytest.MonkeyPatch) -> None:
    # The drive's kind is injected: no network drive, and no call to one.
    _nothing_opened(monkeypatch, drive=False)
    asked: list[str] = []
    monkeypatch.setattr(acting, "_drive_kind", lambda d: asked.append(d) or ("network" if d == "Z:" else ""))
    folder = "Z:\\clients"
    for text in ("Z:\\clients\\x.pdf", "Z:\\clients\\sub\\x.pdf"):
        for as_is in (False, True):
            path, why = acting.check_save_path(SimpleNamespace(workspace=folder, task_scope=None), text, as_is=as_is)
            assert (path, why) == ("", _network_words(folder)), (text, why)
    assert set(asked) == {"Z:"}


def test_a_chat_whose_folder_leads_to_a_share_has_every_path_refused_in_its_own_words(
    ws: Path, monkeypatch: pytest.MonkeyPatch, plain: None
) -> None:
    # A link to a share: resolve() gives the share (as it does for a folder
    # on a network drive). Faked: no share is reached.
    from iron_jarvis.tools import base

    real = Path.resolve

    def opened(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("opened")

    monkeypatch.setattr(acting, "_drive_kind", lambda d: "")
    monkeypatch.setattr(Path, "resolve",
                        lambda self, strict=False: Path("\\\\nas\\share\\clients") if self == ws else real(self, strict))
    monkeypatch.setattr(base, "safe_path", opened)
    for as_is in (False, True):
        assert acting.check_save_path(_ctx(ws), str(ws / "x.pdf"), as_is=as_is) == ("", _network_words(ws))


def test_this_pcs_own_drives_are_not_on_the_network(ws: Path, monkeypatch: pytest.MonkeyPatch, plain: None) -> None:
    monkeypatch.setattr(acting, "_drive_kind", lambda d: "")
    for local in ("\\\\?\\C:\\work", "\\\\.\\C:\\work", "C:\\work", str(ws)):
        assert acting._folder_kind(Path(local)) != "network", local
    assert acting.check_save_path(_ctx(ws), str(ws / "x.pdf"))[1] == ""


class _OnTheNetworkWhileOpen(H.Answers):
    """A card during which the chat's folder becomes one on the network."""

    def __init__(self, state: dict[str, bool], *answers: Any) -> None:
        super().__init__(*answers)
        self.state = state

    async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        if name == "desktop_key":
            self.state["net"] = True
        return await super().__call__(req, ctx, name=name, args=args)


@pytest.mark.parametrize("door", ["typing", "a commit", "after its card", "the child's answer, typing",
                                  "the child's answer, a press"])
async def test_every_door_says_only_the_network_words_and_nothing_reaches_the_child(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, plain: None, door: str
) -> None:
    # Each caller of check_save_path (acting._then): the words alone, never
    # a tail that asks for a full path typed into the box.
    work = db_dir / "work"
    full = str(work / "x.pdf")
    state = {"net": door != "after its card"}
    monkeypatch.setattr(acting, "_folder_kind", lambda folder: "network" if state["net"] else "")
    if door == "typing":
        res, act, _answers = await _type(db_dir, monkeypatch, full)
        sent: list[str] = []
    elif door == "a commit":
        res, act, _answers = await _press_save(db_dir, monkeypatch, full)
        sent = []
    elif door == "after its card":  # Enter in the box asks first; the folder changed while the card was open
        act, look, tools = _setup_owned(db_dir, monkeypatch)
        turn = open_chat_turn(_OnTheNetworkWhileOpen(state, "allow", "allow"))
        try:
            c = H.ctx(work, turn)
            assert (await look.execute({"program": "Notes"}, c)).ok is True
            typed = await tools["desktop_type"].execute({"program": "Notes", "control": "42.1.7.1.1", "text": full}, c)
            assert typed.ok is True, typed.error
            res = await tools["desktop_key"].execute({"program": "Notes", "control": "42.1.7.1.1", "key": "Enter"}, c)
        finally:
            close_chat_turn(turn)
        assert state["net"] is True
        sent = ["set_value"]
    else:  # a dialog the look did not show: the child finds it and answers with the box's path
        monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES]))
        act = H.FakeAct({"ok": False, "code": "check_path", "path": full})
        monkeypatch.setattr(desktop_client, "act", act)
        store = H.store(db_dir / "db")
        store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
        store.switch(H.NOTES["path"], "act")
        look = desktop_tools.DesktopLookTool(store, H.Bus())
        tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
        call = (("desktop_type", {"control": "42.1.3", "text": full}) if door.endswith("typing")
                else ("desktop_press", {"control": "42.1.2"}))
        turn = open_chat_turn(H.Answers("allow", "allow"))
        try:
            c = H.ctx(work, turn)
            assert (await look.execute({"program": "Notes"}, c)).ok is True
            res = await tools[call[0]].execute({"program": "Notes", **call[1]}, c)
        finally:
            close_chat_turn(turn)
        sent = [call[0].replace("desktop_type", "set_value").replace("desktop_press", "press")]
    assert res.ok is False and res.error == _network_words(work), res.error
    assert [r["action"] for r in act.requests] == sent  # nothing typed or pressed after it
