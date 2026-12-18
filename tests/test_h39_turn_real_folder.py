"""H-39 (item 23, H-37's fifth review): the OWNER's own chat in a client's
folder reached by another name.

A chat opened through a junction (a symbolic link elsewhere) or an 8.3 short
name into a client's folder that the client list keeps plainly was read AS
WRITTEN: it got no client block (none of the client's preferences), its turn
was outside every client's folder, and what was recorded there was no one's,
so it could be told in another client's chat. Now the turn's own folder and a
recorded row's folder are also read where they REALLY are
(``wall.real_folder``, H-37's ``real.real_path``), remembered for
``wall.REAL_TTL_S``, never on the event loop, never for another computer's
path. The reviewer's probe was ``probe_prefs_rev5.py``.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from iron_jarvis.workmap.clients import block, real, store, wall
from tests.test_clients_wall_v1499 import make_map
from tests.test_h37_real_folders import _junction, _plain, _short
from tests.test_next_leaps_44a_app_tasks import H_ID, scene  # noqa: F401 - `scene` is a fixture

S_ID = "client_0000000000b2"


@pytest.fixture(autouse=True)
def _fresh_memory():
    wall.forget_real_folders()
    yield
    wall.forget_real_folders()


def _firm(tmp_path, monkeypatch):
    """Hartleys and Smith, each confirmed by its plain folder (long names, so
    Windows makes 8.3 short names)."""
    h = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    s = tmp_path / "Clients Folder Longname" / "Smith Partners Longname"
    for f in (h, s):
        f.mkdir(parents=True)
    monkeypatch.setattr(store, "load_map", lambda engine: make_map(
        confirmed=[(H_ID, "Hartleys", [str(h)]), (S_ID, "Smith", [str(s)])]))
    return h, s


def _other_name(tmp_path, folder, by: str) -> str:
    if by == "junction":
        link = _plain(tmp_path) / "via"
        _junction(link, folder)
        return str(link)
    return _short(folder)


@pytest.mark.parametrize("by", ["junction", "short"])
def test_a_chat_opened_by_another_name_in_a_clients_folder_is_the_clients(scene, tmp_path, monkeypatch, by):  # noqa: F811
    h, _s = _firm(tmp_path, monkeypatch)
    other = _other_name(tmp_path, h, by)
    # Its turn is in Hartleys' folder, as the plain spelling's is.
    for folder in (str(h), other):
        turn = wall.turn_wall(scene.platform.engine, folder, "")
        assert turn.ok and turn.owner == "client:" + H_ID, (by, folder, turn)
        assert turn.client is not None and turn.client.client_id == H_ID
        # It gets Hartleys' block (the client's preferences ride on it).
        text = block.client_block_or_raise(scene.platform, folder=folder, local=True)
        assert text.startswith("# Client: Hartleys"), (by, folder, text)
    # Control: a plain folder of no client is no one's and gets no block.
    plain = _plain(tmp_path, "Nobodys Folder Longname")
    turn = wall.turn_wall(scene.platform.engine, str(plain), "")
    assert turn.ok and turn.owner is None
    assert block.client_block_or_raise(scene.platform, folder=str(plain), local=True) == ""


@pytest.mark.parametrize("by", ["junction", "short"])
def test_work_recorded_by_another_name_is_never_told_in_another_clients_chat(scene, tmp_path, monkeypatch, by):  # noqa: F811
    h, s = _firm(tmp_path, monkeypatch)
    other = _other_name(tmp_path, h, by)
    smith_turn, cmap = wall.turn_and_map(scene.platform.engine, str(s), "")
    assert smith_turn.owner == "client:" + S_ID
    for folder in (str(h), other):
        assert wall.may_tell(smith_turn, cmap, folder=folder, title="March notes") is False, (by, folder)
        assert wall.owners_of(cmap, folder=folder) == frozenset({"client:" + H_ID}), (by, folder)
    # Hartleys' own chat, by the other name, is told it.
    h_turn, cmap = wall.turn_and_map(scene.platform.engine, other, "")
    assert wall.may_tell(h_turn, cmap, folder=other, title="March notes") is True
    # Control: work in a plain folder of no client is told in Smith's chat, as before.
    plain = _plain(tmp_path, "Nobodys Folder Longname")
    assert wall.may_tell(smith_turn, cmap, folder=str(plain), title="March notes") is True


def test_a_chat_opened_by_another_name_on_the_clients_folder_above_them_spans_them(scene, tmp_path, monkeypatch):  # noqa: F811
    """A turn whose folder, where it really is, HOLDS clients' folders (the
    folder above them) spans them, like the plain spelling: it is not told
    their work as if it were no one's."""
    h, _s = _firm(tmp_path, monkeypatch)
    link = _plain(tmp_path) / "all-clients"
    _junction(link, h.parent)
    for folder in (str(h.parent), str(link)):
        turn = wall.turn_wall(scene.platform.engine, folder, "")
        assert turn.ok and turn.spans is True and turn.owner is None, (folder, turn)
    plain = _plain(tmp_path, "Nobodys Folder Longname")
    assert wall.turn_wall(scene.platform.engine, str(plain), "").spans is False


def test_a_folders_real_place_is_read_once_a_while_never_on_the_event_loop_nor_another_computers(
        tmp_path, monkeypatch):
    """The disk is asked once per folder per ``REAL_TTL_S`` (time through the
    module's clock), never from the event loop's own thread (a blocking read
    there would hold every chat), and never for another computer's path
    (``real.real_path`` gives None for it without looking)."""
    asked: list[str] = []
    real_path = real.real_path

    def counting(path, **kw):
        asked.append(str(path))
        return real_path(path, **kw)

    monkeypatch.setattr(real, "real_path", counting)
    now = [1000.0]
    monkeypatch.setattr(wall, "_now", lambda: now[0])
    target = _plain(tmp_path, "Target Folder Longname")
    link = _plain(tmp_path) / "via"
    _junction(link, target)
    want = os.path.realpath(str(target))
    assert wall.real_folder(str(link)) == want
    assert wall.real_folder(str(link)) == want and len(asked) == 1  # remembered
    now[0] += wall.REAL_TTL_S + 1
    assert wall.real_folder(str(link)) == want and len(asked) == 2  # read again after the period
    # A folder that is where it is written: nothing new to say.
    assert wall.real_folder(str(target)) is None
    # On the event loop's own thread: never read (the text answer stands).
    wall.forget_real_folders()
    asked.clear()

    async def on_loop():
        return wall.real_folder(str(link))

    assert asyncio.run(on_loop()) is None and asked == []
    # Off the loop again it is read.
    assert wall.real_folder(str(link)) == want and len(asked) == 1
