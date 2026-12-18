"""H-37: a client's work stays in Jarvis however another app names the folder.

The wall another app meets (next leaps 44-a/44-b/44-c, ``mcpserver/app_work``
and the chat an app records, ``workmap/reported``) compared folders by TEXT.
One folder has many spellings: its 8.3 short name (``CLIENT~1\\HARTLE~1``), a
junction or a link into it, a path relative to the run's folder, ``~``. Each
spelling here is the confirmed client's folder, and each, before H-37, sent
the client's work to the app (the validator's probes p8 and p9 through the
real MCP door). Now every place the door decides "is this a client's?" from
a path goes through ONE helper (``workmap/clients/real.forms``) and the client
list's own folders are where they really are too (``real.real_map``).

The 8.3 cases need Windows with short names on the test's drive (skipped,
saying so, where the OS makes none: Linux, or a volume with 8.3 names off).
A "junction" is a real junction on Windows (``_winapi.CreateJunction``) and a
symbolic link elsewhere (the same thing to the wall).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session
from iron_jarvis.mcpserver import app_work
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.workflows.models import WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workmap import outside, reported
from iron_jarvis.workmap.clients import real, store, wall
from tests.test_clients_wall_v1499 import make_map
from tests.test_jarvis_connector_v1528 import Door, _key
from tests.test_next_leaps_44a_app_tasks import (  # noqa: F401 - `scene` is a fixture
    CLAUDE,
    H_ID,
    McpApp,
    _door,
    _script,
    _seeded,
    _switch,
    _task_id,
    _text,
    scene,
)

FEE = "The notes say the agreed fee is 4,200 and the launch moves to Friday."
SENT = "4,200"


@pytest.fixture(autouse=True)
def _not_scratch(monkeypatch):
    monkeypatch.setattr(outside, "SCRATCH_MARKERS", ())


# --------------------------------------------------------------------------- #
# spellings of one folder
# --------------------------------------------------------------------------- #
def _short(path) -> str:
    """The 8.3 short name of ``path``; the test is SKIPPED where the OS makes
    none (not Windows, or 8.3 names are off on that drive)."""
    if os.name != "nt":
        pytest.skip("8.3 short names exist only on Windows")
    import ctypes

    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 1024)
    if not n or buf.value == str(path):
        pytest.skip("this drive makes no 8.3 short names")
    return buf.value


def _junction(link, target) -> None:
    """A junction (Windows) or a symbolic link (elsewhere) ``link`` -> ``target``."""
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
    except OSError as exc:  # pragma: no cover - only where the OS refuses
        pytest.skip(f"the OS could not make a junction or link here: {exc}")


def _client(tmp_path, monkeypatch, *, recorded=None):
    """Hartleys is a confirmed client whose folder is
    ``Clients Folder Longname/Hartleys Holdings Longname`` (long names, so
    Windows gives them 8.3 short names; no segment is the client's name).
    ``recorded(folder)``: the spelling the client list keeps (default: as is)."""
    c = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    c.mkdir(parents=True)
    (c / "notes.md").write_text("Fee agreed: 4,200.", encoding="utf-8")
    kept = recorded(c) if recorded else str(c)
    monkeypatch.setattr(store, "load_map", lambda engine: make_map(confirmed=[(H_ID, "Hartleys", [kept])]))
    return c


def _plain(tmp_path, name: str = "Projects"):
    p = tmp_path / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def _linked(tmp_path, c):
    """``(plain, link)``: a plain folder, and ``plain/sub/shared``, a junction
    into ``c`` one level down (so ``plain`` itself holds no link)."""
    plain = _plain(tmp_path)
    (plain / "sub").mkdir(exist_ok=True)
    link = plain / "sub" / "shared"
    _junction(link, c)
    return plain, link


def _on(scene, monkeypatch) -> None:
    _door(scene)
    assert _switch(scene, CLAUDE, True).status_code == 200
    monkeypatch.setitem(scene.platform.permissions._base, "write_file", "allow")
    monkeypatch.setitem(scene.platform.permissions._base, "read_file", "allow")


def _ask(scene, folder: str, moves=None) -> tuple[str, str]:
    """One task from Claude desktop in ``folder``; the app waits for its end."""
    _script(scene, moves or [FEE])

    async def go():
        async with McpApp(scene, _key(scene, CLAUDE)) as app:
            tid = _task_id(await app.call("jarvis_task_start", {"words": "what did we agree", "folder": folder}))
            got = {}
            for _ in range(60):
                got = await app.call("jarvis_task_check", {"id": tid, "wait_s": 1})
                if "still working" not in _text(got) and "waiting" not in _text(got):
                    break
            return tid, _text(got)

    return asyncio.run(go())


def _workspace(scene, tid: str) -> str:
    with session_scope(scene.engine) as db:
        return str(db.get(Session, tid).workspace_path or "")


def _same(a, b) -> bool:
    """One folder (the test's own temporary folder may itself be spelled
    short: CI's ``RUNNER~1``)."""
    def norm(p):
        return os.path.normcase(os.path.realpath(str(p)))

    return norm(a) == norm(b)


# --------------------------------------------------------------------------- #
# the helper itself
# --------------------------------------------------------------------------- #
def test_every_spelling_of_a_folder_resolves_to_where_it_really_is(tmp_path, monkeypatch):
    c = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    c.mkdir(parents=True)
    plain = _plain(tmp_path)
    _junction(plain / "shared", c)
    assert _same(real.real_path(str(plain / "shared")), c), "a junction or link is followed"
    assert [_same(x, c) for x in real.links_in(str(plain))] == [True], "the link one level in"
    assert _same(real.real_path("shared/notes.md", base=str(plain)), c / "notes.md"), "relative, in its folder"
    assert real.real_path("shared/notes.md") is None, "relative with no folder to read it in: unresolved"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    home_spelling = "~/Clients Folder Longname/Hartleys Holdings Longname"
    assert _same(real.real_path(home_spelling), c), "the home folder filled in"
    if os.name == "nt":
        assert _same(real.real_path(_short(c)), c), "an 8.3 name made long"


@pytest.mark.skipif(sys.platform != "win32", reason="another computer's paths are a Windows spelling")
def test_another_computers_folder_is_never_looked_up_and_is_unresolved(monkeypatch):
    looked: list[str] = []
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: looked.append(p) or p)
    for path in (r"\\server\share\Clients", "//server/share/x", r"\\?\UNC\server\share\x"):
        assert real.forms(path) is None, path
    monkeypatch.setattr(real, "_remote_drive", lambda p: p.upper().startswith("Z:"))
    assert real.forms(r"Z:\Clients\Hartleys") is None, "a network drive"
    assert looked == [], "nothing was looked up"
    assert real.forms('"\\\\n".join(x)') is not None, "two slashes with no computer and share: text, as before"


# --------------------------------------------------------------------------- #
# entry point 1: a task (44-a), through the real MCP door
# --------------------------------------------------------------------------- #
def test_a_task_in_a_clients_folder_by_its_short_name_keeps_the_result(scene, tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    short = _short(c)
    _on(scene, monkeypatch)
    tid, text = _ask(scene, short)
    assert SENT not in text, text
    assert text == app_work.HELD_CLIENT.format(words="Done", link=app_work.run_link(tid))
    kept = _workspace(scene, tid)
    assert os.path.normcase(kept) == os.path.normcase(os.path.realpath(c)), "the task works in the folder itself"


def test_a_task_in_a_junction_into_a_clients_folder_keeps_the_result(scene, tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    _plain_folder, link = _linked(tmp_path, c)
    _on(scene, monkeypatch)
    tid, text = _ask(scene, str(link))
    assert SENT not in text, text
    assert text == app_work.HELD_CLIENT.format(words="Done", link=app_work.run_link(tid))
    # The control: the same task in a plain folder sends the answer.
    other = _plain(tmp_path, "Elsewhere")
    _tid, told = _ask(scene, str(other))
    assert SENT in told


def test_a_task_whose_record_reads_a_clients_file_through_a_relative_path_keeps_the_result(
        scene, tmp_path, monkeypatch):
    """The task's folder is plain; one call reads ``sub/shared/notes.md``,
    where ``sub/shared`` is a junction into the client's folder; a command
    line does the same."""
    c = _client(tmp_path, monkeypatch)
    plain, link = _linked(tmp_path, c)
    clean = _seeded(scene, plain, [({"path": "notes/today.md"}, "ok")])
    assert app_work.held_back(scene.platform, clean, FEE, []) == "", "the control"
    row = _seeded(scene, plain, [({"path": "sub/shared/notes.md"}, "Fee agreed: 4,200.")])
    assert app_work.held_back(scene.platform, row, FEE, []) == "client"
    # spelled for the system it runs on: a backslash is no separator on Linux
    lines = ["cat sub/shared/notes.md"] + ([r"type sub\shared\notes.md"] if os.name == "nt" else [])
    for line in lines:
        cmd = _seeded(scene, plain, [({"command": line}, "Fee agreed: 4,200.")])
        assert app_work.held_back(scene.platform, cmd, FEE, []) == "client", f"a relative path in {line!r}"


def test_a_run_folder_that_holds_a_junction_into_a_clients_folder_keeps_the_result(scene, tmp_path, monkeypatch):
    """``cd shared`` then a bare file name names no path at all: the run's
    folder HOLDS a link that leads into the client's folder."""
    c = _client(tmp_path, monkeypatch)
    plain, link = _linked(tmp_path, c)
    bare = _seeded(scene, plain / "sub", [({"command": "cd shared"}, ""), ({"command": "type notes.md"}, "4,200")])
    assert app_work.held_back(scene.platform, bare, FEE, []) == "client"
    clean = _seeded(scene, plain, [({"command": "cd sub"}, ""), ({"command": "type notes.md"}, "4,200")])
    assert app_work.held_back(scene.platform, clean, FEE, []) == "", "the control: one level up holds no link"


def test_a_relative_task_folder_starts_nothing(scene, tmp_path, monkeypatch):
    _client(tmp_path, monkeypatch)
    _on(scene, monkeypatch)
    _script(scene, [FEE])

    async def go():
        async with McpApp(scene, _key(scene, CLAUDE)) as app:
            return _text(await app.call("jarvis_task_start", {
                "words": "what did we agree", "folder": "Clients Folder Longname/Hartleys Holdings Longname"}))

    text = asyncio.run(go())
    assert text.startswith("Nothing was started"), text


@pytest.mark.skipif(sys.platform != "win32", reason="another computer's paths are a Windows spelling")
def test_a_task_folder_on_another_computer_is_refused_without_looking_it_up(scene, monkeypatch):
    looked: list[str] = []
    real_isdir = os.path.isdir
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: looked.append(p) or p)
    where, problem = app_work.task_folder(r"\\server\share\Clients")
    assert (where, problem) == ("", app_work.FOLDER_ELSEWHERE)
    assert looked == [] and real_isdir is os.path.isdir


# --------------------------------------------------------------------------- #
# entry point 2: a workflow run another app started (44-b)
# --------------------------------------------------------------------------- #
def _workflow(scene, folder: str, paths=()) -> WorkflowRunRecord:
    from iron_jarvis.workflows.engine import WorkflowEngine

    WorkflowStore(scene.engine).save("Weekly note", [{"name": "write", "task": "Write the weekly note."}],
                                     folder=folder)
    wf = WorkflowStore(scene.engine).load_def("Weekly note")
    rec = WorkflowEngine(scene.platform, scene.platform.orchestrator).create_record(wf, started_by="app:" + CLAUDE)
    with session_scope(scene.engine) as db:
        row = db.get(WorkflowRunRecord, rec.id)
        row.status = "completed"
        row.outputs_json = json.dumps({"write": {"status": "completed", "summary": FEE,
                                                 "created_paths": list(paths)}})
        db.add(row)
        db.commit()
        db.refresh(row)
        db.expunge(row)
    return row


def _sent(got: dict) -> bool:
    return SENT in got["words"]


def test_a_workflow_run_in_a_clients_folder_by_any_spelling_keeps_the_result(scene, tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    plain, link = _linked(tmp_path, c)
    assert _sent(app_work.workflow_answer_for(scene.platform, _workflow(scene, str(plain)))), "the control"
    rel = app_work.workflow_answer_for(scene.platform, _workflow(scene, str(plain), ["sub/shared/weekly.md"]))
    assert rel["held"] == "client" and not _sent(rel), "a relative file, in the workflow's folder"
    got = app_work.workflow_answer_for(scene.platform, _workflow(scene, str(link)))
    assert got["held"] == "client" and not _sent(got), "a junction"
    offered, ok = app_work.offered_workflows(scene.platform)
    assert ok and offered == [], "a saved workflow in a junction into a client's folder is not offered"
    if os.name == "nt":
        got = app_work.workflow_answer_for(scene.platform, _workflow(scene, _short(c)))
        assert got["held"] == "client" and not _sent(got), "an 8.3 name"


# --------------------------------------------------------------------------- #
# entry point 3: a draft (44-c)
# --------------------------------------------------------------------------- #
ROW_TASK = "draft it"


def _draft_held(scene, plain, files: list[str]) -> str:
    row = _seeded(scene, plain, [], task=ROW_TASK, summary="Wrote it.")
    found = app_work.drafts([f for f in files if os.path.isabs(f)])
    return app_work.held_back(scene.platform, row, "Wrote it.", app_work._for_the_wall(files, found),
                              texts=[d.text for d in found])


def test_a_draft_in_a_clients_folder_by_any_spelling_keeps_the_result(scene, tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    (c / "letter.md").write_text("Plain words, nothing named.", encoding="utf-8")
    plain, link = _linked(tmp_path, c)
    (plain / "mine.md").write_text("Plain words, nothing named.", encoding="utf-8")
    assert _draft_held(scene, plain, [str(plain / "mine.md")]) == "", "the control"
    assert _draft_held(scene, plain, [str(link / "letter.md")]) == "client", "a junction"
    assert _draft_held(scene, plain, ["sub/shared/letter.md"]) == "client", "relative, in the run's folder"
    if os.name == "nt":
        assert _draft_held(scene, plain, [_short(c / "letter.md")]) == "client", "an 8.3 name"


@pytest.mark.skipif(sys.platform != "win32", reason="another computer's paths are a Windows spelling")
def test_a_draft_on_another_computer_is_never_looked_up_nor_read(monkeypatch):
    looked: list[str] = []
    monkeypatch.setattr(os.path, "isfile", lambda p: looked.append(str(p)) or True)
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: looked.append(str(p)) or p)
    assert app_work.drafts([r"\\server\share\letter.md", r"\\server\share\x.txt"]) == []
    assert looked == []


def test_a_draft_written_in_a_junction_into_a_clients_folder_goes_back_as_the_link_only(
        scene, tmp_path, monkeypatch):
    """Through the real door: the app names a junction into the client's
    folder as the task's folder, and its model saves the draft there."""
    c = _client(tmp_path, monkeypatch)
    _plain_folder, link = _linked(tmp_path, c)
    _on(scene, monkeypatch)
    tid, text = _ask(scene, str(link), [
        [ToolCall(id="c1", name="write_file", arguments={"path": "follow-up.md", "content": FEE})],
        "Wrote the follow-up.",
    ])
    assert (c / "follow-up.md").read_text(encoding="utf-8") == FEE, "the draft is in the client's folder"
    assert SENT not in text, text
    assert text == app_work.HELD_CLIENT.format(words="Done", link=app_work.run_link(tid))


# --------------------------------------------------------------------------- #
# entry point 4: a chat an app records (44-c)
# --------------------------------------------------------------------------- #
def _record_chat(scene, folders: list[str], title: str) -> dict:
    _door(scene)
    r = Door(scene, _key(scene, CLAUDE)).call("chat_record", {"title": title, "folders": folders})
    assert r.status_code == 200, r.text
    with session_scope(scene.engine) as db:
        from iron_jarvis.workmap.models import ReportedChat

        row = [x for x in db.exec(select(ReportedChat)) if x.title == title][0]
        return reported.view(row)


def _outside_told(scene, folder: str) -> bool:
    turn, cmap = wall.outside_and_map(scene.engine)
    return wall.may_tell(turn, cmap, folder=folder) and not cmap.spans(folder)


def test_a_chat_recorded_in_a_clients_folder_by_any_spelling_is_the_clients(scene, tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    plain, link = _linked(tmp_path, c)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    spellings = {
        "a junction": str(link),
        "the home folder": "~/Clients Folder Longname/Hartleys Holdings Longname",
    }
    if os.name == "nt":
        spellings["an 8.3 name"] = _short(c)
    control = _record_chat(scene, [str(plain)], "plain")
    assert len(control["folders"]) == 1 and _same(control["folder"], plain), "the control"
    assert _outside_told(scene, control["folder"]), "the control"
    for how, spelled in spellings.items():
        kept = _record_chat(scene, [spelled], how)
        assert len(kept["folders"]) == 1 and _same(kept["folder"], c), how
        assert not _outside_told(scene, kept["folder"]), how
    assert _record_chat(scene, ["Clients Folder Longname/Hartleys Holdings Longname"], "relative")["folders"] == []


# --------------------------------------------------------------------------- #
# the client list's own folders, where they really are
# --------------------------------------------------------------------------- #
def test_a_client_folder_recorded_by_another_spelling_still_holds_the_long_folder(scene, tmp_path, monkeypatch):
    plain = _plain(tmp_path)
    holder = {}

    def by_junction(c):
        _junction(plain / "kept-as", c)
        holder["c"] = c
        return str(plain / "kept-as")

    _client(tmp_path, monkeypatch, recorded=by_junction)
    c = holder["c"]
    row = _seeded(scene, c, [])
    assert app_work.held_back(scene.platform, row, FEE, []) == "client", "the client list's junction"
    clean = _seeded(scene, _plain(tmp_path, "Elsewhere"), [])
    assert app_work.held_back(scene.platform, clean, FEE, []) == "", "the control"


# --------------------------------------------------------------------------- #
# every door to another app, and the owner's own walls, read the client list
# where it really is (H-37 review: the record keeps the REAL folder now)
# --------------------------------------------------------------------------- #
def _kept_by(spelling: str, plain, holder: dict):
    """``recorded`` for :func:`_client`: the client list keeps the folder by
    a junction (``plain/kept-as``) or by its 8.3 short name."""
    def kept_as(c):
        holder["c"] = c
        if spelling == "an 8.3 name":
            return _short(c)
        _junction(plain / "kept-as", c)
        return str(plain / "kept-as")

    return kept_as


def _searched(scene, args: dict) -> str:
    r = Door(scene, _key(scene, CLAUDE)).call("work_search", args)
    assert r.status_code == 200, r.text
    return r.json()["result"]["content"][0]["text"]


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_work_search_never_tells_a_chat_kept_where_a_client_folder_spelled_otherwise_really_is(
        scene, tmp_path, monkeypatch, spelling):
    holder: dict = {}
    _client(tmp_path, monkeypatch, recorded=_kept_by(spelling, _plain(tmp_path), holder))
    c = holder["c"]
    kept = _record_chat(scene, [str(c)], "Quarterly follow-up notes")
    assert _same(kept["folder"], c), "the record keeps the folder where it really is"
    _record_chat(scene, [str(_plain(tmp_path, "Elsewhere"))], "Weekly garden plan")
    assert "Weekly garden plan" in _searched(scene, {"query": "Weekly garden plan"}), "the control"
    for args in ({"query": "Quarterly follow-up notes"}, {"folder": str(c)}):
        assert "Quarterly follow-up" not in _searched(scene, args), (spelling, args)


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_running_work_is_never_told_to_an_app_where_a_client_folder_spelled_otherwise_really_is(
        scene, tmp_path, monkeypatch, spelling):
    from iron_jarvis.workmap import running

    holder: dict = {}
    _client(tmp_path, monkeypatch, recorded=_kept_by(spelling, _plain(tmp_path), holder))
    c = holder["c"]
    other = _plain(tmp_path, "Elsewhere")
    monkeypatch.setattr(running, "_rows", lambda platform: [
        {"where": "Chat › Code", "title": "Tidy the follow-up", "folder": os.path.realpath(c),
         "waiting": False, "held": False},
        {"where": "Chat › Code", "title": "Weekly garden plan", "folder": str(other),
         "waiting": False, "held": False},
    ])
    text = running.running_block(scene.platform)
    assert "Weekly garden plan" in text, "the control"
    assert "Tidy the follow-up" not in text, spelling



@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_an_app_runs_own_lookups_read_the_client_list_where_it_really_is(scene, tmp_path, monkeypatch, spelling):
    """A task another app started looks up work behind that app's wall
    (``turn.outside``, built by the agent runtime): the map its lookups load
    (``lookup._load_map``) is the client list where it really is too."""
    from iron_jarvis.workmap import lookup
    from iron_jarvis.workmap.clients import TurnWall

    holder: dict = {}
    _client(tmp_path, monkeypatch, recorded=_kept_by(spelling, _plain(tmp_path), holder))
    c = holder["c"]
    other = _plain(tmp_path, "Elsewhere")
    turn, cmap = lookup._load_map(scene.engine, TurnWall(ok=True, outside=True))
    assert turn.ok and wall.may_tell(turn, cmap, folder=str(other)), "the control"
    assert not wall.may_tell(turn, cmap, folder=os.path.realpath(c)), spelling
    # H-37 review round 3: the owner's own walls read it so too.
    owners = wall.owners_of(wall.map_for(TurnWall(ok=True), store.load_map(scene.engine)),
                            folder=os.path.realpath(c))
    assert owners == frozenset({f"client:{H_ID}"}), (spelling, owners)


# --------------------------------------------------------------------------- #
# H-37 review round 2: the OWNER's own walls still see a client's
# work an app spelled the way the client list does; a spelling that cannot be
# resolved is never told to another app; every wall of an app's run reads the
# client list where it really is
# --------------------------------------------------------------------------- #
B_ID = "client_0000000000b2"


def _two_clients(tmp_path, monkeypatch, spelling: str):
    """Hartleys, kept on the client list by ``spelling`` (a junction or its
    8.3 name), and Bensons at a plain folder. ``(c, recorded, b)``."""
    holder: dict = {}
    kept_as = _kept_by(spelling, _plain(tmp_path), holder)
    c = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    c.mkdir(parents=True)
    recorded = kept_as(c)
    b = tmp_path / "Other Folder Longname" / "Bensons Place"
    b.mkdir(parents=True)
    monkeypatch.setattr(store, "load_map", lambda engine: make_map(
        confirmed=[(H_ID, "Hartleys", [recorded]), (B_ID, "Bensons", [str(b)])]))
    return c, recorded, b


def _owner_found(scene, turn, cmap, query: str):
    from iron_jarvis.workmap import lookup

    got = lookup.lookup(scene.platform, turn=turn, cmap=cmap, query=query)
    return [r.get("title") for r in got.rows], got.held_back


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_an_owner_turn_in_another_clients_folder_is_never_told_a_chat_the_app_spelled_as_the_client_list_does(
        scene, tmp_path, monkeypatch, spelling):
    c, recorded, b = _two_clients(tmp_path, monkeypatch, spelling)
    kept = _record_chat(scene, [recorded], "Quarterly follow-up notes")
    assert _same(kept["folder"], c), "kept where it really is: every wall reads the client list so too"
    _record_chat(scene, [str(_plain(tmp_path, "Elsewhere"))], "Weekly garden plan")
    turn, cmap = wall.turn_and_map(scene.engine, str(b), "")
    assert turn.ok and turn.owner == f"client:{B_ID}", turn
    titles, _held = _owner_found(scene, turn, cmap, "Weekly garden plan")
    assert "Weekly garden plan" in titles, "the control"
    titles, held = _owner_found(scene, turn, cmap, "Quarterly follow-up notes")
    assert "Quarterly follow-up notes" not in titles and held >= 1, (spelling, titles, held)
    # Another app is still never told it either.
    assert "Quarterly follow-up" not in _searched(scene, {"query": "Quarterly follow-up notes"}), spelling


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_a_task_the_app_starts_in_a_client_folder_spelled_as_the_client_list_does_is_that_clients(
        scene, tmp_path, monkeypatch, spelling):
    c, recorded, b = _two_clients(tmp_path, monkeypatch, spelling)
    where, problem = app_work.task_folder(recorded, scene.engine)
    assert problem == "" and _same(where, c), "kept where it really is"
    other = _plain(tmp_path, "Elsewhere")
    assert _same(app_work.task_folder(str(other), scene.engine)[0], other), "the control"
    _on(scene, monkeypatch)
    tid, text = _ask(scene, recorded)
    assert SENT not in text, text
    kept = _workspace(scene, tid)
    _turn, cmap = wall.turn_and_map(scene.engine, str(b), "")
    owners = wall.owners_of(cmap, folder=kept)
    assert owners == frozenset({f"client:{H_ID}"}), (spelling, kept, owners)


# --------------------------------------------------------------------------- #
# H-37 review round 3: the order does not matter. The app records a chat and
# starts a task FIRST; the owner adds the client by that same spelling LATER.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_a_chat_and_a_task_recorded_before_the_client_is_added_by_that_spelling_stay_the_clients(
        scene, tmp_path, monkeypatch, spelling):
    holder: dict = {}
    kept_as = _kept_by(spelling, _plain(tmp_path), holder)
    c = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    c.mkdir(parents=True)
    recorded = kept_as(c)
    b = tmp_path / "Other Folder Longname" / "Bensons Place"
    b.mkdir(parents=True)
    other = _plain(tmp_path, "Elsewhere")
    # Bensons is the only client while the app records and starts its work.
    maps = {"m": make_map(confirmed=[(B_ID, "Bensons", [str(b)])])}
    monkeypatch.setattr(store, "load_map", lambda engine: maps["m"])
    _record_chat(scene, [recorded], "Quarterly follow-up notes")
    _record_chat(scene, [str(other)], "Weekly garden plan")
    _on(scene, monkeypatch)
    tid, _text_ = _ask(scene, recorded)
    ctl, _ctl_text = _ask(scene, str(other))
    # Then the owner adds Hartleys by the SAME spelling the app wrote.
    maps["m"] = make_map(confirmed=[(H_ID, "Hartleys", [recorded]), (B_ID, "Bensons", [str(b)])])
    turn, cmap = wall.turn_and_map(scene.engine, str(b), "")
    assert turn.ok and turn.owner == f"client:{B_ID}", turn
    titles, _held = _owner_found(scene, turn, cmap, "Weekly garden plan")
    assert "Weekly garden plan" in titles, "the control"
    titles, held = _owner_found(scene, turn, cmap, "Quarterly follow-up notes")
    assert "Quarterly follow-up notes" not in titles and held >= 1, (spelling, titles, held)
    told = wall.tell_passages(scene.engine, turn, [(wall.PASSAGE_RUN, ctl, "what did we agree", ""),
                                                   (wall.PASSAGE_RUN, tid, "what did we agree", "")])
    assert told == [True, False], (spelling, "the task", told)
    # Another app is never told either.
    assert "Quarterly follow-up" not in _searched(scene, {"query": "Quarterly follow-up notes"}), spelling


@pytest.mark.skipif(sys.platform != "win32", reason="a share or a network drive is a Windows spelling")
@pytest.mark.parametrize("how", ["this PC's own share", "a network drive"])
def test_a_chat_recorded_by_a_spelling_that_cannot_be_resolved_is_never_told_to_another_app(
        scene, tmp_path, monkeypatch, how):
    c = _client(tmp_path, monkeypatch)
    if how == "this PC's own share":
        spelled = "\\\\localhost\\" + str(c)[0].lower() + "$" + str(c)[2:]
    else:
        monkeypatch.setattr(real, "_remote_drive", lambda p: str(p).upper().startswith("Z:"))
        spelled = "Z:" + str(c)[2:]
    _record_chat(scene, [str(_plain(tmp_path, "Elsewhere"))], "Weekly garden plan")
    kept = _record_chat(scene, [spelled], "Quarterly follow-up notes")
    assert kept["folder"] == spelled, "another computer's spelling: kept as written, never looked up"
    assert "Weekly garden plan" in _searched(scene, {"query": "Weekly garden plan"}), "the control"
    for args in ({"query": "Quarterly follow-up notes"}, {"folder": spelled}):
        assert "Quarterly follow-up" not in _searched(scene, args), (how, args)


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_an_app_runs_notes_memories_and_file_passages_read_the_client_list_where_it_really_is(
        scene, tmp_path, monkeypatch, spelling):
    """``agents/files`` (notebook notes), ``memory/origin`` (memories) and
    ``memory/fabric`` (file passages) under another app's wall read the
    client list where it really is (``wall.map_for``), like ``lookup``."""
    from types import SimpleNamespace

    from iron_jarvis.agents import files as notebook
    from iron_jarvis.memory import origin
    from iron_jarvis.memory.fabric import FabricHit, MemoryFabric
    from iron_jarvis.workmap.clients import TurnWall

    holder: dict = {}
    _client(tmp_path, monkeypatch, recorded=_kept_by(spelling, _plain(tmp_path), holder))
    where = os.path.realpath(holder["c"])
    other = str(_plain(tmp_path, "Elsewhere"))

    def memory(folder):
        return SimpleNamespace(origin_session="s1", origin_folder=folder, text="a note", layer="", scope_id=None)

    fabric = object.__new__(MemoryFabric)
    fabric.engine = scene.engine
    hits = [FabricHit(source="files", ref=p, snippet="a line", score=1.0, extra={"path": p})
            for p in (os.path.join(other, "a.md"), os.path.join(where, "notes.md"))]
    with wall.turn_scope(TurnWall(ok=True, outside=True)):
        verdicts = notebook._told_verdicts([(other, ["a"], ["a"]), (where, ["b"], ["b"])], engine=scene.engine)
        assert verdicts == [True, False], (spelling, "notebook notes", verdicts)
        told = origin.told(scene.engine, [memory(other), memory(where)])
        assert told == [True, False], (spelling, "memories", told)
        kept = [h.ref for h in fabric._walled_files(hits)]
        assert kept == [hits[0].ref], (spelling, "file passages", kept)


def test_a_report_kept_where_its_folder_really_is_still_finds_the_coding_tools_chat_in_a_junction(tmp_path):
    """A coding tool's own files keep the folder it ran in as it was spelled
    (a junction); its report is kept where that folder really is: the two
    are one folder (``reported.folder_keys``), so the summary still goes
    beside its chat."""
    from datetime import datetime

    c = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    c.mkdir(parents=True)
    link = _plain(tmp_path) / "work"
    _junction(link, c)
    chat = {"id": "x1", "folder": str(link), "started": "2026-11-11T09:00:00+00:00",
            "ended": "2026-11-11T09:20:00+00:00"}
    rep = {"folder": os.path.realpath(c), "ended": datetime(2026, 11, 11, 9, 15).isoformat()}
    assert reported.match_codex([rep], [chat]) == {"x1": rep}
    elsewhere = {**rep, "folder": str(_plain(tmp_path, "Elsewhere"))}
    assert reported.match_codex([elsewhere], [chat]) == {}, "the control"


# --------------------------------------------------------------------------- #
# H-37 review round 4: the record keeps an app's folder where it really is, so
# EVERY wall that reads the client list itself (a suggestion told in a chat,
# the phone guard, repeats, offers, the inbox, the client block and page,
# rollups, standing, the work map and terminal routes) reads it where it
# really is too (``store.load_wall_map``). Before, a client added by a
# junction or an 8.3 name owned none of its app's work on those walls.
# --------------------------------------------------------------------------- #
def _app_task(tmp_path, monkeypatch, spelling):
    """Hartleys (kept by ``spelling``) and Bensons; an app's task started in
    Hartleys' folder by the client list's own spelling, kept where it really
    is. ``(c, recorded, b, where, other)``."""
    c, recorded, b = _two_clients(tmp_path, monkeypatch, spelling)
    where, problem = app_work.task_folder(recorded)
    assert problem == "" and _same(where, c), "kept where it really is"
    return c, recorded, b, where, str(_plain(tmp_path, "Elsewhere"))


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_a_suggestion_about_an_apps_task_in_a_client_folder_is_never_told_in_another_clients_chat(
        tmp_path, monkeypatch, spelling):
    from types import SimpleNamespace

    from iron_jarvis.inbox import tools as inbox_tools

    _c, recorded, b, where, other = _app_task(tmp_path, monkeypatch, spelling)
    platform = SimpleNamespace(engine=object())

    def told_in(chat_folder: str) -> list[bool]:
        items = [{"kind": "noticed", "title": "Quarterly follow-up did not finish", "extra": {"folder": f}}
                 for f in (other, where)]
        with wall.turn_scope(wall.turn_wall(platform.engine, chat_folder, "")):
            inbox_tools.wall_noticed(platform, items)
        return [not (it.get("extra") or {}).get("walled") for it in items]

    assert told_in(recorded) == [True, True], (spelling, "the control: Hartleys' own chat")
    assert told_in(str(b)) == [True, False], (spelling, "Bensons' chat")


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_a_suggestion_about_an_apps_task_in_a_client_folder_is_never_sent_to_the_phone(
        tmp_path, monkeypatch, spelling):
    from types import SimpleNamespace

    from iron_jarvis.motivation import notice_phone

    _c, _recorded, _b, where, other = _app_task(tmp_path, monkeypatch, spelling)
    platform = SimpleNamespace(engine=object())
    ctl = SimpleNamespace(folder=other, title="Weekly garden plan did not finish")
    assert notice_phone.client_folder(platform, ctl) is False, "the control: nobody's work may be sent"
    p = SimpleNamespace(folder=where, title="Quarterly follow-up did not finish")
    assert notice_phone.client_folder(platform, p) is True, (spelling, where)


#: The callers that may read the client list AS RECORDED (``store.load_map``
#: itself), each for a reason that is not "whose is this folder?": the
#: list's own module, the turn's wall (text, then ``map_for``), the client
#: settings (they show and change the list as the owner wrote it) and the
#: sorter (a client's folders as written, to place a file in; its owner
#: question reads ``real_map``). Every other caller reads
#: ``store.load_wall_map`` or wraps the list in ``wall.map_for``.
_RECORDED_READERS = {
    "workmap/clients/store.py",
    "workmap/clients/wall.py",
    "settings/records_clients.py",
    "documents/sort_memory.py",
}


def test_every_wall_reads_the_client_list_where_it_really_is():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"
    call = re.compile(r"\bload_map\(")
    found: list[str] = []
    for f in sorted(root.rglob("*.py")):
        rel = f.relative_to(root).as_posix()
        text = f.read_text(encoding="utf-8").replace("\r\n", "\n")
        for n, line in enumerate(text.split("\n"), 1):
            if not call.search(line) or line.lstrip().startswith(("#", "def ")):
                continue
            if "map_for(" in line or rel in _RECORDED_READERS:
                continue
            found.append(f"{rel}:{n}: {line.strip()}")
    assert found == [], "read the client list through store.load_wall_map:\n" + "\n".join(found)


@pytest.mark.parametrize("spelling", ["a junction", "an 8.3 name"])
def test_a_turn_where_a_client_folder_really_is_gets_the_client_block_saying_each_other_folder_once(
        scene, tmp_path, monkeypatch, spelling):
    from iron_jarvis.workmap.clients import block

    holder: dict = {}
    kept_as = _kept_by(spelling, _plain(tmp_path), holder)
    c = tmp_path / "Clients Folder Longname" / "Hartleys Holdings Longname"
    c.mkdir(parents=True)
    recorded = kept_as(c)
    # Hartleys' second folder is on the list by the same kind of spelling.
    second = _plain(tmp_path, "Second Folder Longname")
    if spelling == "an 8.3 name":
        second_kept = _short(second)
    else:
        _junction(_plain(tmp_path) / "second-as", second)
        second_kept = str(_plain(tmp_path) / "second-as")
    monkeypatch.setattr(store, "load_map", lambda engine: make_map(
        confirmed=[(H_ID, "Hartleys", [recorded, second_kept])]))
    for turn_folder in (str(c), recorded):
        text = block.client_block_or_raise(scene.platform, folder=turn_folder, local=True)
        assert "Hartleys" in text, (spelling, turn_folder, text)
        others = [ln[2:] for ln in text.splitlines() if ln.startswith("- ")]
        assert others == [second_kept], (spelling, turn_folder, others)
