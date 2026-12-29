"""29-a (R3.9): night tasks in the sealed room, and what their record says.

* "Sealed" is READ FROM THE LEDGER (``harness/night_room.record_words``):
  the sealed sentence only when every command row of the task (its turn's
  and its helpers') says ``room`` or ran nothing at all; one row that ran
  anywhere else and the old sentence stays, with "Not sealed: …".
* D-29.1: a task uses the room by itself once a room works on this PC and
  its folder's room is set up; otherwise it runs as before and says why it
  was not sealed (``decide``).
* End to end with a fake engine on PATH and the real app: the Tonight list
  offers ONE card per folder with no answer; after the yes, the night's own
  pass runs the setup step BEFORE the first turn, the model's command runs in
  the room, and the morning row says the sealed sentence; a folder with no
  answer runs as before and says it was not sealed; a setup step that fails
  fails the task in words with nothing run.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_guard as G
from iron_jarvis.harness import night_room as NR
from iron_jarvis.sandbox import room as R
from tests import _sealed_room_fake as F

SPEC = {"image": "alpine:3.20", "deps": [], "at": "2026-11-29T00:00:00"}


def _row(engine, session_id: str, *, tool="shell", ok=True, confinement=None, rehearsed=False) -> None:
    with session_scope(engine) as db:
        db.add(ToolInvocation(session_id=session_id, agent_run_id="r", tool=tool, ok=ok,
                              confinement=confinement, rehearsed=rehearsed))
        db.commit()


# --------------------------------------------------------------------------- #
# the record, read from the ledger
# --------------------------------------------------------------------------- #


def test_the_sealed_sentence_only_when_every_command_row_says_room(platform):
    engine = platform.engine
    _row(engine, "build:t-all", confinement="room")
    _row(engine, "build:t-all", tool="process_start", confinement="room")
    _row(engine, "build:t-all", ok=False, confinement="room-refused")
    assert NR.record_words(engine, "t-all", [], {R.SETUP_KEY: SPEC}) == (True, NR.SEALED)


def test_one_row_that_ran_on_the_pc_and_it_is_not_sealed(platform):
    engine = platform.engine
    _row(engine, "build:t-one", confinement="room")
    _row(engine, "build:t-one", confinement="native")
    sealed, words = NR.record_words(engine, "t-one", [], {R.SETUP_KEY: SPEC})
    assert sealed is False
    assert words == NR.not_sealed_words(NR.ROWS_OUTSIDE)
    assert words.startswith("Not sealed: ")


def test_a_helpers_command_counts_too(platform):
    engine = platform.engine
    _row(engine, "build:t-help", confinement="room")
    _row(engine, "helper-sess-9", confinement="native")
    messages = [{"role": "assistant", "helpers": [{"id": "h1", "session": "helper-sess-9"}]}]
    assert NR.record_words(engine, "t-help", messages, {R.SETUP_KEY: SPEC})[0] is False
    # The same rows without the helper named: its row is not the task's.
    assert NR.record_words(engine, "t-help", [], {R.SETUP_KEY: SPEC})[0] is True


def test_a_call_refused_before_it_ran_and_a_rehearsal_are_not_counted(platform):
    engine = platform.engine
    _row(engine, "build:t-ref", confinement="room")
    _row(engine, "build:t-ref", ok=False, confinement=None)  # the gate refused it: nothing ran
    _row(engine, "build:t-ref", confinement="native", rehearsed=True)
    assert NR.record_words(engine, "t-ref", [], {R.SETUP_KEY: SPEC})[0] is True
    # A row that RAN with no confinement word is not proof of anything.
    _row(engine, "build:t-ref", ok=True, confinement=None)
    assert NR.record_words(engine, "t-ref", [], {R.SETUP_KEY: SPEC})[0] is False


def test_a_session_that_was_never_sealed_never_says_sealed(platform):
    engine = platform.engine
    _row(engine, "build:t-never", confinement="room")
    assert NR.record_words(engine, "t-never", [], {}) == (False, "")


# --------------------------------------------------------------------------- #
# deciding (D-29.1)
# --------------------------------------------------------------------------- #


def test_decide_says_why_a_task_is_not_sealed(platform, tmp_path, monkeypatch):
    from iron_jarvis.harness import folder_defaults as FD

    eng = F.install(tmp_path, monkeypatch)
    try:
        folder = str(tmp_path / "proj")
        task = {"folder": folder, "try_on": []}
        cfg = platform.config
        assert NR.decide(cfg, platform.engine, task) == (None, NR.NOT_SET_UP)
        FD.save_room(platform.engine, folder, {"answer": "no", "at": "2026-11-29T00:00:00"})
        assert NR.decide(cfg, platform.engine, task) == (None, NR.DECLINED)
        FD.save_room(platform.engine, folder, {"answer": "yes", "image": "alpine:3.20", "prepare": "",
                                               "dep_paths": [], "at": "2026-11-29T00:00:00"})
        recipe, why = NR.decide(cfg, platform.engine, task)
        assert why == "" and recipe["image"] == "alpine:3.20"
        assert NR.decide(cfg, platform.engine, {**task, "try_on": [{"provider": "a"}]}) == (None, NR.TRY_ON)
        cfg.night_sealed = False
        assert NR.decide(cfg, platform.engine, task) == (None, NR.OFF)
        cfg.night_sealed = True
        eng.set("down")
        R.forget_status()
        recipe, why = NR.decide(cfg, platform.engine, task)
        assert recipe is None and "not running" in why
        eng.set("down", False)
        eng.set("ostype", text="windows")
        R.forget_status()
        recipe, why = NR.decide(cfg, platform.engine, task)
        assert recipe is None and "Linux containers" in why
    finally:
        R.reset_for_tests()


def test_a_folders_answer_survives_its_other_defaults_being_saved(platform, tmp_path):
    from iron_jarvis.harness import folder_defaults as FD

    folder = str(tmp_path / "proj")
    FD.save_room(platform.engine, folder, {"answer": "yes", "image": "node:20-slim", "prepare": "npm ci",
                                           "dep_paths": ["node_modules"], "at": "2026-11-29T00:00:00"})
    FD.save(platform.engine, folder, "code", {"approval_mode": "accept_edits"})
    FD.save_checks(platform.engine, folder, {"command": "npm test", "confirmed_at": "2026-11-29T00:00:00"})
    kept = FD.read_room(platform.engine, folder)
    assert kept and kept["image"] == "node:20-slim" and kept["dep_paths"] == ["node_modules"]
    assert FD.read(platform.engine, folder)["code"]["approval_mode"] == "accept_edits"
    assert FD.read_checks(platform.engine, folder)["command"] == "npm test"


def test_the_first_guess_comes_from_the_folders_files(tmp_path):
    py = tmp_path / "py"
    py.mkdir()
    (py / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    assert NR.guess(py)["image"] == NR.PYTHON_IMAGE and NR.guess(py)["dep_paths"] == [".venv"]
    js = tmp_path / "js"
    js.mkdir()
    (js / "package.json").write_text("{}", encoding="utf-8")
    (js / "package-lock.json").write_text("{}", encoding="utf-8")
    assert NR.guess(js) == {"image": NR.NODE_IMAGE, "prepare": "npm ci", "dep_paths": ["node_modules"], "ports": []}
    assert NR.guess(tmp_path / "empty")["prepare"] == ""
    # 29-b: the page door's first guess is the port the folder's dev server serves.
    (js / "package.json").write_text('{"scripts": {"dev": "vite --host"}}', encoding="utf-8")
    assert NR.guess(js)["ports"] == [5173]
    (js / "package.json").write_text('{"scripts": {"dev": "next dev"}}', encoding="utf-8")
    assert NR.guess(js)["ports"] == [3000]
    (py / "manage.py").write_text("", encoding="utf-8")
    assert NR.guess(py)["ports"] == [8000]
    assert NR.guess(tmp_path / "empty")["ports"] == []


@pytest.mark.parametrize("lock,name,field,want", [
    ("pnpm-lock.yaml", "pnpm", "pnpm@8.15.4+sha256.abc", "pnpm@8.15.4"),
    ("pnpm-lock.yaml", "pnpm", "", "pnpm@9"),
    ("yarn.lock", "yarn", "yarn@1.22.19", "yarn@1.22.19"),
    ("yarn.lock", "yarn", "pnpm@8.0.0", "yarn@1"),
])
def test_a_package_manager_the_image_lacks_is_kept_where_the_room_can_run_it(tmp_path, lock, name, field, want):
    """Review (29-a): ``corepack enable`` in the setup step left pnpm in that
    step's own throwaway home, so the room (a new box from the same image,
    with no network) had no pnpm and the folder's checks could not run. Now
    the setup step installs the folder's own package manager (its
    ``packageManager`` version) into a package folder that is KEPT like the
    packages and mounted in the room, and every command in the room finds
    that folder's tools first on its PATH."""
    import json

    from iron_jarvis.sandbox import room as R

    js = tmp_path / "js"
    js.mkdir()
    (js / "package.json").write_text(json.dumps({"packageManager": field} if field else {}), encoding="utf-8")
    (js / lock).write_text("", encoding="utf-8")
    g = NR.guess(js)
    assert g["image"] == NR.NODE_IMAGE
    assert g["dep_paths"] == ["node_modules", R.TOOLS_DIR], "the package manager is kept between nights"
    assert R.check_dep_paths(g["dep_paths"]) == g["dep_paths"]
    assert g["prepare"].startswith(f"npm install -g -q --prefix /workspace/{R.TOOLS_DIR} {want} && ")
    assert f"{R.TOOLS_DIR}/bin/{name} install --frozen-lockfile" in g["prepare"]
    assert "corepack" not in g["prepare"]
    # every command in the room has that folder's tools first on its PATH
    assert f'PATH="/workspace/{R.TOOLS_DIR}/bin:$PATH"' in R.WRAPPER and "export PATH" in R.WRAPPER
    assert R.WRAPPER.index("export PATH") < R.WRAPPER.index('sh -c "$2"')


def test_files_that_run_by_themselves_are_listed(tmp_path):
    import subprocess

    repo = tmp_path / "r"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "one"], cwd=repo, check=True, capture_output=True)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()
    # a night task's own copy is a LINKED copy (its .git is git's link file)
    copy = tmp_path / "r-worktrees" / "t"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "ij/t", str(copy)], cwd=repo, check=True,
                   capture_output=True)
    repo = copy
    (repo / ".husky").mkdir()
    (repo / ".husky" / "pre-commit").write_text("echo hi\n", encoding="utf-8")
    (repo / "package.json").write_text("{}\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    found = NR.self_running(str(repo), base)
    assert sorted(found) == [".husky/pre-commit", "package.json"]
    words = NR.self_running_words(found)
    assert ".husky/pre-commit" in words and "before you merge" in words


# --------------------------------------------------------------------------- #
# end to end: the real app, the night's own pass, a fake engine
# --------------------------------------------------------------------------- #


def _local(h: int, m: int = 0) -> datetime:
    return datetime(2026, 10, 26, h, m).astimezone()


@pytest.fixture
def night_app(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_git_v1375 import no_real_gh

    no_real_gh(monkeypatch)
    eng = F.install(tmp_path, monkeypatch)
    app = create_app(str(tmp_path / "home"))
    monkeypatch.setattr(N, "CLOCK", lambda: _local(23, 30))
    yield app, eng
    R.reset_for_tests()


async def _ended(app, task_id: str) -> dict:
    from iron_jarvis.daemon.routes import night as night_routes

    d = app.state.d
    end = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < end:
        await night_routes.settle_running(d)
        task = N.get_task(app.state.platform.engine, task_id)
        if task["state"] in N.ENDED:
            return task
        await asyncio.sleep(0.1)
    raise AssertionError(f"night task {task_id} did not end: {N.get_task(app.state.platform.engine, task_id)}")


def _cmd(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


async def test_a_night_task_in_a_set_up_folder_runs_sealed_and_says_so(tmp_path, night_app):
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, asgi_get, setup_of, wire

    app, eng = night_app
    repo = make_repo(tmp_path / "proj")
    wire(app, Script([
        [ToolCall(id="c1", name="Bash", arguments={"command": _cmd("open('sealed.txt','w').write('x')")})],
        "Done: wrote sealed.txt.",
    ]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "SEALED-ONE: write it"})
    assert status == 201, task
    # The Tonight list offers ONE card for the folder, naming the image and its source.
    status, listing = await asgi_get(app, "/build/night")
    assert status == 200
    asks = listing["room"]["asks"]
    assert [a["folder"] for a in asks] == [str(repo)]
    assert asks[0]["source"] == "Docker Hub" and asks[0]["engine"] == "Docker"
    status, view = await asgi(app, "POST", "/build/night/room", {
        "folder": str(repo), "answer": "yes", "image": "alpine:3.20", "prepare": "echo ready", "dep_paths": [".venv"],
    })
    assert status == 200, view
    assert view["ready"] is True and view["folders"][0]["answer"] == "yes"
    status, listing = await asgi_get(app, "/build/night")
    assert listing["room"]["asks"] == []  # asked once

    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]]
    done = await _ended(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    assert ("sealed", NR.SEALED) in kinds, kinds
    assert not any(t == G.NOT_CONFINED for _k, t in kinds)
    setup = setup_of(app, done["thread_id"])
    assert setup.get(R.SETUP_KEY, {}).get("image") == "alpine:3.20"
    worktree = Path(setup["git"]["worktree"])
    assert (worktree / "sealed.txt").exists()
    assert not (repo / "sealed.txt").exists()
    calls = eng.calls()
    prep = [i for i, c in enumerate(calls) if c[:2] == ["run", "--rm"]]
    start = [i for i, c in enumerate(calls) if c[:2] == ["run", "-d"]]
    execs = [i for i, c in enumerate(calls) if c[:1] == ["exec"] and "sealed.txt" in c[-1]]
    # The setup step ran first, then the room, then the model's command.
    assert prep and start and execs and prep[0] < start[0] < execs[0]
    assert calls[prep[0]][-1] == "echo ready"
    # The room is gone with the task's programs.
    room_name = calls[start[0]][calls[start[0]].index("--name") + 1]
    assert ["rm", "-f", room_name] in calls[start[0]:]
    with session_scope(app.state.platform.engine) as db:
        from sqlmodel import select

        rows = list(db.exec(select(ToolInvocation.confinement).where(
            ToolInvocation.session_id == f"build:{done['thread_id']}").where(ToolInvocation.tool == "shell")))
    assert rows and set(rows) == {"room"}


async def test_no_tonight_card_for_a_folder_whose_repository_holds_a_sign_in(tmp_path, night_app, monkeypatch):
    """Review of 29-e (round 4): a night task in a SUBFOLDER of a repository
    that is, or holds, a sign-in is never put in a room (it runs as before,
    "Not sealed" and why), so the Tonight list asks nothing for its folder."""
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import asgi, asgi_get

    app, _eng = night_app
    repo = make_repo(tmp_path / "proj")
    sub = repo / "scripts"
    sub.mkdir()
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(sub), "words": "SUB-ONE: tidy it"})
    assert status == 201, task
    # the control: nothing held, so the folder's card is offered
    status, listing = await asgi_get(app, "/build/night")
    assert status == 200 and len(listing["room"]["asks"]) == 1, listing["room"]
    for where in (repo, repo / ".codex"):  # the repository IS it, then HOLDS it
        where.mkdir(exist_ok=True)
        monkeypatch.setenv("CODEX_HOME", str(where))
        # C15-C5: a subfolder inside the sign-in folder is refused directly too,
        # while a subfolder next to a sibling .codex directory still requires the repo check.
        if where == repo:
            assert "holds Codex's sign-in" in R.sign_in_misfit(("its folder", str(sub))), where
        else:
            assert R.sign_in_misfit(("its folder", str(sub))) == "", where  # only its repository can catch it
        status, listing = await asgi_get(app, "/build/night")
        assert status == 200 and listing["room"]["asks"] == [], (where, listing["room"])


async def test_a_folder_with_no_answer_runs_as_before_and_says_not_sealed(tmp_path, night_app):
    from iron_jarvis.daemon.routes import night as night_routes
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, wire

    app, eng = night_app
    repo = make_repo(tmp_path / "proj")
    wire(app, Script(["Done: nothing to do."]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "PLAIN-ONE"})
    assert status == 201
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]]
    done = await _ended(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    assert ("not_sealed", NR.not_sealed_words(NR.NOT_SET_UP)) in kinds, kinds
    assert ("info", G.NOT_CONFINED) in kinds
    assert not any(k == "sealed" for k, _t in kinds)
    assert not [c for c in eng.calls() if c[:1] == ["run"]]


async def test_a_setup_step_that_fails_fails_the_task_in_words_and_runs_nothing(tmp_path, night_app):
    from iron_jarvis.daemon.routes import night as night_routes
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, wire

    app, eng = night_app
    repo = make_repo(tmp_path / "proj")
    script = wire(app, Script(["Never said."]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "BROKEN-SETUP"})
    assert status == 201
    status, _view = await asgi(app, "POST", "/build/night/room", {
        "folder": str(repo), "answer": "yes", "image": "alpine:3.20", "prepare": "npm ci", "dep_paths": [],
    })
    assert status == 200
    eng.set("fail_prepare")
    await night_routes.night_pass(app.state.d)
    done = N.get_task(app.state.platform.engine, task["id"])
    assert done["state"] == N.FAILED, done
    text = " ".join(n["text"] for n in done["notes"])
    assert "Its sealed room could not be set up" in text and "Nothing ran on your PC" in text
    assert "could not install" in text
    assert not [c for c in eng.calls() if c[:1] == ["exec"]]
    assert script.calls == []  # no model was asked


async def test_an_image_that_is_missing_is_downloaded_only_after_the_folders_yes(tmp_path, night_app):
    from iron_jarvis.daemon.routes import night as night_routes
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, wire

    app, eng = night_app
    repo = make_repo(tmp_path / "proj")
    wire(app, Script(["Done."]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "PULL-ONE"})
    assert status == 201
    status, _view = await asgi(app, "POST", "/build/night/room", {
        "folder": str(repo), "answer": "yes", "image": "python:3.12-slim", "prepare": "", "dep_paths": [],
    })
    assert status == 200
    await night_routes.night_pass(app.state.d)
    await _ended(app, task["id"])
    assert ["pull", "python:3.12-slim"] in eng.calls()
