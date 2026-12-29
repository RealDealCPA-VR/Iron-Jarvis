"""29-e (R5.22): your own coding tools and the sealed room (idea 29; choice
D-29.4 "Not yet": a coding tool's sign-in is not placed inside a room).

What the user gets: a Build › Code session's Session tab (and chat's
``coding_tool_protection``) says what the session's tool ITSELF reported
about its own protection — Codex from its own answer when the conversation
opened, every other tool "does not report" — and that the sealed room is not
offered for it yet, with where it is.

Pinned here:

* THE LABEL IS READ, NEVER GUESSED (``hosted/protection``): through the real
  fake harness, the line follows what Codex answered even where it differs
  from the protection Iron Jarvis asked for; an answer with no ``sandbox``
  is "did not say"; a tool that reports nothing says so in every mode; after
  a switch of tool the earlier tool's report is not said.
* NO SIGN-IN FILE ENTERS A ROOM WITHOUT THE D-29.4 YES
  (``sandbox/room_signin``): no coding tool is offered the room
  (``RUNS_IN_ROOM`` is empty); a copy that is or holds a sign-in folder (each
  tool's, the accounts', GitHub's, Iron Jarvis's own keys) starts NO room of
  any kind (Docker's, bubblewrap's, the small Linux's) before anything is
  made; bubblewrap never borrows a folder that holds one, and a sign-in
  inside a system folder it shows means no such room on this PC; a room's
  command line never names one.
* A coding tool never starts in a sealed room's copy (or a folder inside
  one): it would run on this PC, outside the room, with what the room wrote.
* Chat answers the same words from the same record, in both lanes.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.core.config import default_permissions
from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import codex as X
from iron_jarvis.hosted import panes as PN
from iron_jarvis.hosted import protection as PR
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import words as W
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox import room_bwrap as RB
from iron_jarvis.sandbox import room_signin as SI
from iron_jarvis.sandbox import room_wsl as RW
from iron_jarvis.settings import records as RR
from iron_jarvis.settings import records_build as RBD
from tests._build_app_helpers_v1409 import FIX, client, new_session, sent, starts, stop_all, until, use_fake

SCENARIO = FIX / "codex_allow.json"


def _recorded_answer() -> dict:
    """Codex 0.157.0's own ``thread/start`` answer, as recorded live."""
    steps = json.loads(SCENARIO.read_text(encoding="utf-8"))["steps"]
    return next(s["out"]["result"] for s in steps if s.get("reply_to") == "thread/start")


def _scenario_with(tmp_path: Path, sandbox) -> Path:
    """The recorded Codex session with ITS answer's ``sandbox`` replaced
    (``None``: the key taken out)."""
    data = json.loads(SCENARIO.read_text(encoding="utf-8"))
    for step in data["steps"]:
        if step.get("reply_to") == "thread/start":
            res = step["out"]["result"]
            if sandbox is None:
                res.pop("sandbox", None)
            else:
                res["sandbox"] = copy.deepcopy(sandbox)
    out = tmp_path / "codex_scenario.json"
    out.write_text(json.dumps(data), encoding="utf-8")
    return out


@pytest.fixture()
def work(tmp_path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


async def _overview_after_a_turn(app, work, tmp_path, monkeypatch, scenario: Path, harness="codex", **extra):
    log = tmp_path / "fake.log"
    use_fake(monkeypatch, "codex_allow", log)
    monkeypatch.setenv("IJ_FAKE_SCENARIO", str(scenario))
    c = client(app)
    turn = None
    try:
        s = await new_session(c, work, harness=harness, **extra)
        # The turn's answer streams until the reply ends (the scenario asks
        # for an approval first): the overview is read while it runs.
        turn = asyncio.ensure_future(
            c.post(f"/build/app/sessions/{s['id']}/turn", json={"text": "x", "turn_id": "t1"}))

        async def said():
            o = (await c.get(f"/build/app/sessions/{s['id']}/overview")).json()
            p = o.get("protection") or {}
            return o if p.get("known") or (p.get("line") and "next start" not in p["line"]) else None

        return s, await until(said), log
    finally:
        await stop_all(app)
        if turn is not None:
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
        await c.aclose()


# --------------------------------------------------------------------------- #
# the label is read, never guessed
# --------------------------------------------------------------------------- #


def test_codex_s_own_answers_in_plain_words():
    rec = PR.from_codex(_recorded_answer())
    assert rec == {"said": True, "kind": PR.OFF, "network": None, "more": 0}
    assert PR.words(rec, "Codex", "linux") == (
        "Codex reports that its own protection is off: its commands can reach your other files and the network.")
    folder = PR.from_codex({"sandbox": {"type": "workspaceWrite", "writableRoots": ["/a", "/b"],
                                        "networkAccess": False}})
    assert PR.words(folder, "Codex", "linux") == (
        "Codex reports that its own protection lets its commands change files only in this folder and 2 other "
        "folders. It reports no network for its commands.")
    one = PR.from_codex({"sandbox": {"type": "workspaceWrite", "writableRoots": ["/a"]}})
    assert PR.words(one, "Codex", "linux").endswith(
        "only in this folder and 1 other folder. It does not say whether its commands can use the network.")
    ro = PR.from_codex({"sandbox": {"type": "readOnly", "networkAccess": True}})
    assert PR.words(ro, "Codex", "linux") == (
        "Codex reports that its own protection lets its commands change no files. It reports that its commands "
        "can use the network.")
    # On Windows a measured fact is added, never a guess about it.
    assert PR.words(ro, "Codex", "win32").endswith(PR.WINDOWS_NOTE)
    outside = PR.from_codex({"sandbox": {"type": "externalSandbox", "networkAccess": "restricted"}})
    assert PR.words(outside, "Codex", "linux") == (
        "Codex reports that it runs inside a protection set up outside it, which Iron Jarvis cannot see. It "
        "reports no network for its commands.")
    assert PR.from_codex({"sandbox": {"type": "somethingNew"}})["kind"] == PR.OTHER
    assert PR.from_codex({"sandbox": "dangerFullAccess"})["kind"] == PR.OTHER
    # No ``sandbox`` in the answer: "did not say" — never off, never on.
    assert PR.from_codex({"model": "m"}) == {"said": False}
    assert PR.from_codex(None) == {"said": False}


@pytest.mark.asyncio
async def test_the_session_tab_says_what_codex_answered_not_what_was_asked(app, work, tmp_path, monkeypatch):
    """Whatever protection Iron Jarvis ASKED for (``codex.MODES``), the line is
    what Codex's own answer said. Two answers that differ, under the same
    mode: the line follows each (a line made from the mode asked for would
    say the same thing twice)."""
    asked = X.MODES["ask"][1]
    _s, o, log = await _overview_after_a_turn(
        app, work, tmp_path, monkeypatch, _scenario_with(tmp_path, {"type": "readOnly", "networkAccess": False}))
    start = next(m for m in sent(log) if m.get("method") == "thread/start")
    assert start["params"]["sandbox"] == asked  # what was asked …
    p = o["protection"]
    assert p["known"] is True and p["kind"] == PR.READ_ONLY  # … is not what is said
    assert p["line"].startswith("Codex reports that its own protection lets its commands change no files.")
    assert p["source"] == "Read from what Codex itself said when this conversation opened."

    app2 = create_app(str(tmp_path / "home2"))
    _s, o2, _log = await _overview_after_a_turn(
        app2, work, tmp_path, monkeypatch, _scenario_with(tmp_path, {"type": "dangerFullAccess"}))
    assert o2["protection"]["kind"] == PR.OFF
    assert o2["protection"]["line"].startswith("Codex reports that its own protection is off")


@pytest.mark.asyncio
async def test_an_answer_with_no_protection_in_it_is_said_as_not_said(app, work, tmp_path, monkeypatch):
    _s, o, _log = await _overview_after_a_turn(app, work, tmp_path, monkeypatch, _scenario_with(tmp_path, None))
    assert o["protection"]["known"] is False
    assert o["protection"]["line"] == (
        "Codex's answer when this conversation opened did not say what its own protection is.")


@pytest.mark.asyncio
async def test_a_tool_that_reports_nothing_says_so_in_every_mode(app, work, tmp_path, monkeypatch):
    """Claude Code's start says its permission MODE (when it asks), never
    where its commands reach: its line is "does not report", in Full access
    too."""
    o = None
    for mode in ("ask", "full"):
        a = create_app(str(tmp_path / f"home-{mode}"))
        extra = {"mode": mode, "confirm": True} if mode == "full" else {}
        _s, o, _log = await _overview_after_a_turn(a, work, tmp_path, monkeypatch, FIX / "claude_allow.json",
                                                   harness="claude-code", **extra)
        assert o["protection"]["known"] is False
        assert o["protection"]["line"] == (
            "Claude Code does not report its own protection to Iron Jarvis, so nothing is said about it here.")
    for harness in S.HARNESSES:
        if harness in PR.REPORTS:
            continue
        # even a session event that carried one (it never does) is not read
        planted = [{"type": "session", "harness": harness, PR.KEY: {"said": True, "kind": PR.READ_ONLY}}]
        got = PR.view(harness, planted)
        assert got["known"] is False and got["line"] == PR.NOT_REPORTED.format(tool=W.label(harness))
    assert PR.REPORTS == frozenset({"codex"})


def test_after_a_switch_of_tool_the_earlier_tools_report_is_not_said():
    said = {"type": "session", "harness": "codex", PR.KEY: {"said": True, "kind": PR.OFF}}
    switch = {"type": "notice", "switch": {"from": "codex", "to": "claude-code"}, "text": "x"}
    row = SimpleNamespace(harness="codex", folder="", id="s1")
    assert PN.session_view(row, [said], None, False)["protection"]["kind"] == PR.OFF
    # Switched away and back: Codex has not answered since, so not yet.
    got = PN.session_view(row, [said, switch], None, False)["protection"]
    assert got["known"] is False and got["line"] == PR.NOT_YET.format(tool="Codex")
    claude = SimpleNamespace(harness="claude-code", folder="", id="s1")
    assert PN.session_view(claude, [said, switch], None, False)["protection"]["line"].startswith(
        "Claude Code does not report")


#: Codex's mode table where a mode change changes what each reply sends
#: (``codex.MODES`` off Windows; on Windows every mode sends full access, so a
#: change there keeps the report true).
LINUX_MODES = {
    "ask": ("untrusted", "workspace-write"), "edits": ("on-request", "workspace-write"),
    "plan": ("untrusted", "workspace-write"), "full": ("never", "danger-full-access"),
}


@pytest.mark.asyncio
async def test_a_mode_change_never_leaves_the_old_report_said_as_current(app, work, tmp_path, monkeypatch):
    """Review of 29-e: Codex answered "only this folder, no network" in Ask
    first; the user then switched to Full access, and every reply from then
    on sends full access. The Session tab and chat must not keep saying the
    narrower report as current. A mode that sends the SAME protection (Auto
    edits beside Ask first) keeps it, and back in Ask first it is said again."""
    monkeypatch.setattr(X, "MODES", dict(LINUX_MODES))
    s, o, _log = await _overview_after_a_turn(
        app, work, tmp_path, monkeypatch,
        _scenario_with(tmp_path, {"type": "workspaceWrite", "writableRoots": [], "networkAccess": False}))
    assert o["protection"]["known"] is True and "only in this folder" in o["protection"]["line"]
    tool = next(t for t in RBD.build_record_tools(app.state.platform) if t.name == "coding_tool_protection")
    c = client(app)
    try:
        r = await c.patch(f"/build/app/sessions/{s['id']}", json={"mode": "full", "confirm": True})
        assert r.status_code == 200, r.text
        p = (await c.get(f"/build/app/sessions/{s['id']}/overview")).json()["protection"]
        assert p["known"] is False and "only in this folder" not in p["line"]
        assert p["line"] == PR.MODE_CHANGED.format(tool="Codex", was="Ask first", now="Full access")
        said = await tool.execute({"session": "Codex"}, SimpleNamespace(session_id="chat-1"))
        assert said.ok and PR.MODE_CHANGED.format(tool="Codex", was="Ask first", now="Full access") in said.output
        assert "only in this folder" not in said.output and said.data["known"] is False
        # back to the mode the report was given in: said again, with its source
        r = await c.patch(f"/build/app/sessions/{s['id']}", json={"mode": "ask"})
        assert r.status_code == 200, r.text
        p = (await c.get(f"/build/app/sessions/{s['id']}/overview")).json()["protection"]
        assert p["known"] is True and "only in this folder" in p["line"]
        said = await tool.execute({"session": "Codex"}, SimpleNamespace(session_id="chat-1"))
        assert "when this conversation opened" in said.output  # the source goes with chat's answer too
    finally:
        await c.aclose()


def test_only_a_mode_that_sends_another_protection_hides_the_report(monkeypatch):
    monkeypatch.setattr(X, "MODES", dict(LINUX_MODES))
    said = {"type": "session", "harness": "codex", "mode": "ask",
            PR.KEY: {"said": True, "kind": PR.FOLDER, "network": False, "more": 0}}
    for mode, current in (("ask", True), ("edits", True), ("plan", True), ("full", False), ("", True),
                          ("no-such-mode", False)):
        row = SimpleNamespace(harness="codex", folder="", id="s1", mode=mode)
        got = PN.session_view(row, [said], None, False)["protection"]
        assert got["known"] is current, mode
        assert ("only in this folder" in got["line"]) is current, mode
    # a report with no mode on it is never said against a known mode
    bare = {k: v for k, v in said.items() if k != "mode"}
    assert PR.view("codex", [bare], mode="ask")["known"] is False
    # on Windows (every mode sends full access) a change keeps the report true
    monkeypatch.setattr(X, "MODES", {"ask": ("untrusted", "danger-full-access"),
                                     "full": ("never", "danger-full-access")})
    assert PR.view("codex", [said], mode="full")["known"] is True


# --------------------------------------------------------------------------- #
# no sign-in file enters a room without the D-29.4 yes
# --------------------------------------------------------------------------- #


def test_no_coding_tool_is_offered_the_sealed_room_yet():
    assert PR.RUNS_IN_ROOM == frozenset()
    for harness in S.HARNESSES:
        got = PR.view(harness, [])
        assert got["in_room"] is False
        assert got["sealed_room"] == PR.ROOM_NOT_YET.format(tool=W.label(harness))
        assert "no sign-in goes into one" in got["sealed_room"]


SIGN_IN_ENV = {
    # variable -> the words the refusal names
    "CODEX_HOME": "Codex's sign-in",
    "CLAUDE_CONFIG_DIR": "Claude Code's sign-in",
    "PI_CODING_AGENT_DIR": "Pi's sign-in",
    "IRONJARVIS_OPENCODE_DATA_DIR": "OpenCode's sign-in",
    "IRONJARVIS_GROK_HOME": "Grok's sign-in",
    "IRONJARVIS_ANTIGRAVITY_HOME": "Antigravity's sign-in",
    "IRON_PROXY_DATA_DIR": "the sign-ins of your accounts",
    "GH_CONFIG_DIR": "the GitHub CLI's sign-in",
}


@pytest.fixture()
def no_sign_ins(monkeypatch, tmp_path):
    """Every sign-in place moved to its own empty folder of this test, so the
    PC's own never count."""
    far = tmp_path / "far"
    for name in SIGN_IN_ENV:
        monkeypatch.setenv(name, str(far / name.lower()))
    monkeypatch.setattr(SI, "_account_homes", lambda: [])
    return far


def test_a_copy_that_is_or_holds_a_sign_in_is_never_put_in_a_room(no_sign_ins, monkeypatch, tmp_path):
    home = tmp_path / "users" / "u"
    home.mkdir(parents=True)
    for name, words in SIGN_IN_ENV.items():
        ws = tmp_path / "proj" / name.lower()
        ws.mkdir(parents=True)
        # the copy HOLDS it
        monkeypatch.setenv(name, str(ws / "kept" / "signin"))
        with pytest.raises(R.RoomRefused) as got:
            R.check_workspace(ws, home)
        assert str(got.value) == f"Its copy of the folder holds {words}, and no sign-in goes into a sealed room.", name
        # the copy IS it
        monkeypatch.setenv(name, str(ws))
        with pytest.raises(R.RoomRefused):
            R.check_workspace(ws, home)
        # C15-C5: a folder INSIDE a sign-in directory is also refused so
        # subfolders like ~/.claude/projects or ~/.iron-proxy/vault never mount
        # into a sealed room; a non-overlapping sibling still passes.
        monkeypatch.setenv(name, str(ws.parent))
        with pytest.raises(R.RoomRefused):
            R.check_workspace(ws, home)
        monkeypatch.setenv(name, str(no_sign_ins / name.lower()))
        assert R.check_workspace(ws, home)
    # Iron Jarvis's own keys (its folder's ``secrets``)
    app_home = tmp_path / "app"
    app_home.mkdir()
    monkeypatch.setitem(R._APP_HOME, "path", str(app_home))
    with pytest.raises(R.RoomRefused) as got:
        R.check_workspace(app_home, home)
    assert "holds Iron Jarvis's own keys" in str(got.value)
    monkeypatch.setitem(R._APP_HOME, "path", "")
    # an account's own home, as Iron-Proxy last reported it
    acct = tmp_path / "proj" / "acct"
    monkeypatch.setattr(SI, "_account_homes", lambda: [str(acct / "home")])
    with pytest.raises(R.RoomRefused) as got:
        R.check_workspace(acct, home)
    assert "the sign-in of one of your accounts" in str(got.value)


def _link(link: Path, target: Path) -> bool:
    """A folder link: a junction on Windows (no rights needed), a symbolic
    link elsewhere. False where this PC cannot make one."""
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
    except (OSError, AttributeError, NotImplementedError):
        return False
    return link.is_dir()


def test_a_sign_in_is_known_where_it_really_is(no_sign_ins, monkeypatch, tmp_path):
    """H-39 (validator V1 on 29-e: each cut stayed green): the relation reads
    where a folder REALLY is. A link to the sign-in folder, and a sign-in
    place given through a link, are the sign-in; with ``realpath`` cut from
    ``_norm`` both pass as other folders."""
    signin = tmp_path / "keep" / "codex"
    signin.mkdir(parents=True)
    (tmp_path / "proj").mkdir()
    link = tmp_path / "proj" / "link"
    if not _link(link, signin):
        pytest.skip("this PC cannot make a folder link here")
    home = tmp_path / "users" / "u"
    home.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(signin))
    with pytest.raises(R.RoomRefused) as got:
        R.check_workspace(link, home)  # a link INTO the sign-in folder
    assert str(got.value) == "Its copy of the folder holds Codex's sign-in, and no sign-in goes into a sealed room."
    monkeypatch.setenv("CODEX_HOME", str(link))  # the place itself named through a link
    with pytest.raises(R.RoomRefused):
        R.check_workspace(signin, home)
    assert SI.held(link, known=[("C", str(signin))]) == "C"
    assert SI.held(signin, known=[("C", str(link))]) == "C"
    assert SI.held(tmp_path / "proj", known=[("C", str(signin))]) == ""  # a folder holding a LINK is not it


@pytest.mark.skipif(os.name != "nt", reason="only a PC that folds the case of names reads two spellings as one")
def test_a_sign_in_is_known_in_any_case_and_written_the_long_way_on_windows(tmp_path):
    """H-39: on Windows ``C:\\Work\\KEPT`` and ``c:\\work\\kept`` are one
    folder (``normcase``; ``realpath`` gives an EXISTING folder its own case,
    so the pin is a place not made yet), and ``\\\\?\\C:\\…`` is the same
    folder written the long way (it was not recognised before H-39)."""
    ws = tmp_path / "ws"
    ws.mkdir()
    # Neither folder exists yet: only normcase makes them one.
    assert SI.held(str(ws) + "\\kept", known=[("C", str(ws) + "\\KEPT\\SignIn")]) == "C"
    assert SI.held(str(ws) + "\\KEPT\\signin", known=[("C", str(ws) + "\\kept\\SIGNIN")]) == "C"
    signin = ws / "signin"
    signin.mkdir()
    long_way, dot_way = "\\\\?\\", "\\\\.\\"
    assert len(long_way) == 4 and long_way.startswith("\\\\?")
    for path, place in ((long_way + str(signin), str(signin)), (str(signin), long_way + str(signin)),
                        (long_way + str(ws), str(signin)), (dot_way + str(signin), str(signin))):
        assert SI.held(path, known=[("C", place)]) == "C", (path, place)
    assert SI.held(long_way + str(tmp_path / "other"), known=[("C", str(signin))]) == ""


@pytest.mark.skipif(os.name != "nt", reason="an admin share (\\\\localhost\\C$) is a Windows spelling")
def test_a_sign_in_is_known_through_this_pcs_admin_share_on_windows(tmp_path, monkeypatch):
    """H-40 part B (the H-39 validator): ``\\\\localhost\\C$\\…`` (and
    ``127.0.0.1``, this PC's own name, the long-way UNC form) is this PC's
    own drive: a copy written that way that holds a sign-in is known. Another
    computer's share is not this PC's."""
    monkeypatch.setenv("COMPUTERNAME", "KILNPC")
    signin = tmp_path / "ws" / "signin"
    signin.mkdir(parents=True)
    drive, rest = str(signin)[0], str(signin)[3:]
    for host in ("localhost", "LOCALHOST", "127.0.0.1", "kilnpc"):
        for path in (f"\\\\{host}\\{drive}$\\{rest}", f"\\\\{host}\\{drive.lower()}$\\{rest}",
                     f"\\\\?\\UNC\\{host}\\{drive}$\\{rest}"):
            assert SI.held(path, known=[("C", str(signin))]) == "C", path
            assert SI.held(str(signin), known=[("C", path)]) == "C", path
    assert SI._plain(f"\\\\otherpc\\{drive}$\\{rest}").startswith("\\\\otherpc")  # noqa: SLF001


def test_claude_codes_account_file_in_the_home_is_a_sign_in(no_sign_ins, monkeypatch, tmp_path):
    """H-39 (validator V1 on 29-e): Claude Code keeps its account in
    ``~/.claude.json`` (beside, not inside, its own folder): a copy that IS
    the home holds it. Cutting that place from ``places`` went green."""
    users = tmp_path / "users" / "u"
    (users / "work").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(users))
    monkeypatch.setenv("USERPROFILE", str(users))
    assert ("Claude Code's sign-in", os.path.join(str(users), ".claude.json")) in SI.places()
    with pytest.raises(R.RoomRefused) as got:
        R.check_workspace(users, tmp_path / "app")
    assert str(got.value) == ("Its copy of the folder holds Claude Code's sign-in, and no sign-in goes into a "
                              "sealed room.")
    assert R.check_workspace(users / "work", tmp_path / "app")  # a folder below the home does not hold it


def _made(monkeypatch) -> list[str]:
    made: list[str] = []
    monkeypatch.setattr(R, "guard_host_git", lambda *_a, **_k: made.append("guard"))
    monkeypatch.setattr(R, "mark_sealed", lambda *_a, **_k: made.append("mark"))
    monkeypatch.setattr(R, "image_present", lambda *_a, **_k: made.append("image") or True)
    return made


def test_every_kind_of_room_refuses_such_a_copy_before_anything_is_made(no_sign_ins, monkeypatch, tmp_path):
    """Docker's or Podman's room, bubblewrap's, and Iron Jarvis's own small
    Linux: each start goes through the ONE check, before it marks, clones,
    mounts or runs anything."""
    made = _made(monkeypatch)
    copy_ = tmp_path / "proj.ij-worktrees" / "s1"
    copy_.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(copy_ / ".codex"))
    monkeypatch.setattr(R, "_engine", lambda: R.Engine("docker", "/usr/bin/docker"))
    monkeypatch.setattr(RB, "engine", lambda: R.Engine("bwrap", "/usr/bin/bwrap"))
    monkeypatch.setattr(RW, "engine", lambda: R.Engine("wsl", "C:/Windows/System32/wsl.exe"))
    monkeypatch.setattr(R.Room, "_clone", lambda self: made.append("clone"))
    home = tmp_path / "home"
    rooms = [
        R.Room("t1", home=home, worktree=str(copy_), branch="ij/t", image="alpine:3.20", deps=[]),
        RB.BwrapRoom("t1", home=home, worktree=str(copy_), branch="ij/t", checkout=str(tmp_path / "proj"),
                     repo=str(tmp_path / "proj")),
        RW.WslRoom("t1", home=home, worktree=str(copy_), branch="ij/t"),
    ]
    for room in rooms:
        with pytest.raises(R.RoomRefused) as got:
            room.start()
        assert "holds Codex's sign-in" in str(got.value), type(room).__name__
        assert room.started is False
    assert made == []


def test_a_copy_made_from_a_folder_that_is_or_holds_a_sign_in_is_never_put_in_a_room(
        no_sign_ins, monkeypatch, tmp_path):
    """Review of 29-e: the copy carries the repository's tracked files, so a
    repository that IS a sign-in folder (a git repository at ~/.codex) or
    HOLDS one (a repository of settings) is refused too — at every kind of
    room's start (the copy's own git link names the repository), at a
    session's switch and at the night's choice, in every kind of room."""
    from iron_jarvis.harness import folder_defaults as FD
    from iron_jarvis.harness import night_room as NR
    from iron_jarvis.harness import sealed_session as SS

    wt = _sealed_copy(tmp_path)
    repo = tmp_path / "proj"
    assert os.path.normcase(R.source_of(wt)) == os.path.normcase(os.path.realpath(repo))
    made = _made(monkeypatch)
    monkeypatch.setattr(R, "_engine", lambda: R.Engine("docker", "/usr/bin/docker"))
    monkeypatch.setattr(RB, "engine", lambda: R.Engine("bwrap", "/usr/bin/bwrap"))
    monkeypatch.setattr(RW, "engine", lambda: R.Engine("wsl", "C:/Windows/System32/wsl.exe"))
    monkeypatch.setattr(R.Room, "_clone", lambda self: made.append("clone"))
    home = tmp_path / "home"
    docker = R.Status(True, R.Engine("docker", "/usr/bin/docker"), "")
    monkeypatch.setattr(R, "status", lambda **_k: docker)
    monkeypatch.setattr(FD, "read_room", lambda *_a, **_k: {"answer": "yes", "image": "alpine:3.20"})
    platform = SimpleNamespace(engine=None, config=SimpleNamespace(home=str(home)))
    config = SimpleNamespace(night_sealed=True)
    # as the doors pass them: Iron Jarvis's own folder beside the others (it
    # holds its own keys, and is never put in a room, so it never refuses)
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(R._APP_HOME, "path", str(home))
    places = (*NR.session_places({"worktree": str(wt), "repo": str(repo)}), (R.OWN_FOLDER, str(home)))
    # the control: nothing held, so the switch and the night's choice go on
    assert SS.folder_ready(platform, str(repo), places)["answer"] == "yes"
    assert NR.decide(config, None, {"folder": str(repo)}, places)[0] is not None
    for where in (repo, repo / ".codex"):  # the repository IS it, then HOLDS it
        monkeypatch.setenv("CODEX_HOME", str(where))
        rooms = [
            R.Room("t1", home=home, worktree=str(wt), branch="ij/s1", image="alpine:3.20", deps=[]),
            RB.BwrapRoom("t1", home=home, worktree=str(wt), branch="ij/s1", checkout=str(repo), repo=str(repo)),
            RW.WslRoom("t1", home=home, worktree=str(wt), branch="ij/s1"),
        ]
        for room in rooms:
            with pytest.raises(R.RoomRefused) as got:
                room.start()
            assert "Its folder holds Codex's sign-in" in str(got.value), (where, type(room).__name__, got.value)
            assert room.started is False
        with pytest.raises(SS.SealRefused) as refused:
            SS.folder_ready(platform, str(repo), places)
        assert refused.value.code == SS.CODE_NOT_AVAILABLE and "holds Codex's sign-in" in str(refused.value)
        recipe, why = NR.decide(config, None, {"folder": str(repo)}, places)
        assert recipe is None and "holds Codex's sign-in" in why
    assert made == []


def test_the_early_checks_read_the_sessions_copy_and_repository_not_only_its_folder(
        no_sign_ins, monkeypatch, tmp_path):
    """Review of 29-e (round 3): a session or night task in a SUBFOLDER of its
    repository. The subfolder neither is nor holds the sign-in; only the
    repository (or the copy) does, so only the places the doors pass
    (``night_room.session_places``) can catch it. The switch says so at once
    and the night task runs as before, "Not sealed" with the reason — never a
    recipe the room's start then refuses."""
    from iron_jarvis.harness import folder_defaults as FD
    from iron_jarvis.harness import night_room as NR
    from iron_jarvis.harness import sealed_session as SS

    wt = _sealed_copy(tmp_path)
    repo = tmp_path / "proj"
    sub = repo / "scripts"
    sub.mkdir()
    docker = R.Status(True, R.Engine("docker", "/usr/bin/docker"), "")
    monkeypatch.setattr(R, "status", lambda **_k: docker)
    monkeypatch.setattr(FD, "read_room", lambda *_a, **_k: {"answer": "yes", "image": "alpine:3.20"})
    home = tmp_path / "home"
    home.mkdir()
    platform = SimpleNamespace(engine=None, config=SimpleNamespace(home=str(home)))
    config = SimpleNamespace(night_sealed=True)
    places = NR.session_places({"worktree": str(wt), "repo": str(repo)})
    # the control: nothing held, so the switch and the night's choice go on
    assert SS.folder_ready(platform, str(sub), places)["answer"] == "yes"
    assert NR.decide(config, None, {"folder": str(sub)}, places)[0] is not None
    # the repository IS the sign-in folder, then the copy IS one
    for where, what in ((repo, "its folder"), (wt, "its copy of the folder")):
        monkeypatch.setenv("CODEX_HOME", str(where))
        # C15-C5: a subfolder inside the sign-in folder is refused directly too,
        # while a sibling outside it remains clean.
        if where == repo:
            assert "holds Codex's sign-in" in R.sign_in_misfit(("its folder", str(sub))), where
        else:
            assert R.sign_in_misfit(("its folder", str(sub))) == "", where
        with pytest.raises(SS.SealRefused) as refused:
            SS.folder_ready(platform, str(sub), places)
        assert refused.value.code == SS.CODE_NOT_AVAILABLE, where
        assert str(refused.value).startswith(f"{what[:1].upper()}{what[1:]} holds Codex's sign-in"), refused.value
        recipe, why = NR.decide(config, None, {"folder": str(sub)}, places)
        assert recipe is None and why.startswith(f"{what} holds Codex's sign-in"), (where, why)


def test_bubblewrap_never_borrows_a_folder_that_holds_a_sign_in(no_sign_ins, monkeypatch, tmp_path):
    home = tmp_path / "home"
    node_prefix = home / ".nvm" / "versions" / "node" / "v20.1.0"
    node = node_prefix / "bin" / "node"
    node.parent.mkdir(parents=True)
    node.write_text("", encoding="utf-8")
    monkeypatch.setattr(RB.shutil, "which", lambda name: str(node) if name == "node" else None)
    main = tmp_path / "proj"
    (main / "node_modules" / ".bin").mkdir(parents=True)
    copy_ = tmp_path / "proj-wt"
    copy_.mkdir()

    def borrowed():
        binds, _env, _words = RB.borrowed(str(copy_), checkout=str(main), repo=str(main), user_home=home)
        return [os.path.normcase(src) for src, _dst in binds]

    prefix = os.path.normcase(os.path.realpath(node_prefix))
    modules = os.path.normcase(os.path.realpath(main / "node_modules"))
    assert prefix in borrowed() and modules in borrowed()  # nothing held: both borrowed
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(node_prefix / "pi"))
    assert prefix not in borrowed()  # a program's own folder holding Pi's sign-in
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(main / "node_modules" / ".pi"))
    assert modules not in borrowed()  # the main folder's node_modules holding it


def test_a_sign_in_inside_a_system_folder_means_no_bubblewrap_room_here(no_sign_ins, monkeypatch, tmp_path):
    own = tmp_path / "sys"
    (own / "codex").mkdir(parents=True)
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(own)))
    ready = R.Status(True, R.Engine("bwrap", "/usr/bin/bwrap"), "")
    assert R._home_holds(ready).ready is True
    monkeypatch.setenv("CODEX_HOME", str(own / "codex"))
    st = R._home_holds(ready)
    assert st.ready is False
    assert st.reason == (f"Codex's sign-in is inside {own}, which a sealed room made by bubblewrap shows whole to "
                         "every command, and no sign-in goes into a sealed room.")
    made = _made(monkeypatch)
    monkeypatch.setattr(RB, "engine", lambda: R.Engine("bwrap", "/usr/bin/bwrap"))
    copy_ = tmp_path / "proj-wt"
    copy_.mkdir()
    room = RB.BwrapRoom("t1", home=tmp_path / "home", worktree=str(copy_), branch="ij/t",
                        checkout=str(tmp_path / "proj"), repo=str(tmp_path / "proj"))
    with pytest.raises(R.RoomRefused) as got:
        room.start()
    assert "Codex's sign-in is inside" in str(got.value)
    assert made == []


def test_no_room_s_command_line_names_a_sign_in(monkeypatch, tmp_path):
    """The rooms' own lines (pure): only the copy, its link and the history
    copy of the PC — never a sign-in folder, however the PC's environment
    names them."""
    for name in SIGN_IN_ENV:
        monkeypatch.setenv(name, str(tmp_path / "signins" / name.lower()))
    signins = [os.path.normcase(str(tmp_path / "signins"))]
    docker = R.room_argv(("docker",), name="ij-room-x", image="alpine:3.20", workspace=str(tmp_path / "wt"),
                         git_dir=str(tmp_path / "git"), git_link=str(tmp_path / "wt" / ".git"), deps=[], label="x",
                         user="1000:1000")
    env = RB.room_env({"PATH": RB.BASE_PATH})
    bwrap = RB.room_argv("/usr/bin/bwrap", env_cmd="/usr/bin/env", system=[("ro", "/usr")], workspace="/srv/wt",
                         git_dir="/srv/git", git_link="/srv/wt/.git", binds=[], env=env, cwd="/workspace",
                         command="true", token="t")
    for line in (docker, bwrap):
        joined = os.path.normcase(" ".join(line))
        assert not any(s in joined for s in signins)
        for name in SIGN_IN_ENV:
            assert name not in " ".join(line)
    assert set(env) <= {"PATH", "HOME", "TMPDIR", "LANG", "TERM", "GIT_DIR", "GIT_WORK_TREE"}


# --------------------------------------------------------------------------- #
# a coding tool never starts in a sealed room's copy
# --------------------------------------------------------------------------- #


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})


def _sealed_copy(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "a.txt", cwd=repo)
    _git("commit", "-q", "-m", "a", cwd=repo)
    wt = tmp_path / "proj.ij-worktrees" / "s1"
    _git("worktree", "add", "-q", "-b", "ij/s1", str(wt), cwd=repo)
    (wt / "sub").mkdir()
    return wt


@pytest.mark.asyncio
async def test_a_coding_tool_never_starts_in_a_sealed_rooms_copy(app, tmp_path, monkeypatch):
    wt = _sealed_copy(tmp_path)
    log = tmp_path / "fake.log"
    use_fake(monkeypatch, "claude_allow", log)
    c = client(app)
    try:
        # Not sealed yet: it starts (the control).
        s0 = await new_session(c, wt)
        first = asyncio.ensure_future(
            c.post(f"/build/app/sessions/{s0['id']}/turn", json={"text": "x", "turn_id": "t0"}))
        await until(lambda: len(starts(log)) == 1)
        await stop_all(app)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await c.aclose()
        # A fresh Iron Jarvis (a stopped one refuses every turn anyway).
        app = create_app(str(tmp_path / "home2"))
        c = client(app)
        R.mark_sealed(wt)
        assert R.in_sealed_copy(wt) and R.in_sealed_copy(wt / "sub")
        words = W.SEALED_COPY.format(label="Claude Code")
        for n, folder in enumerate((wt, wt / "sub")):
            s = await new_session(c, folder)
            r = await asyncio.wait_for(
                c.post(f"/build/app/sessions/{s['id']}/turn", json={"text": "x", "turn_id": f"t{n + 1}"}), 30)
            said = r.text + " " + await _last_error(c, s["id"])
            assert words in said.replace("\\u203a", "›"), said[-800:]
        assert len(starts(log)) == 1  # nothing started in the sealed copy
    finally:
        await stop_all(app)
        await c.aclose()


class _FakeTerminals:
    """Records each pane made (nothing is spawned)."""

    def __init__(self) -> None:
        self.made: list[dict] = []

    def list(self):
        return []

    def get(self, _pid):
        return None

    def resolve_accounts(self, _request):
        return None

    def create(self, **kw):
        self.made.append(kw)
        return SimpleNamespace(shell="bash", start_autodrain=lambda: None, write=lambda _t: None,
                               id="term-1", recipe_outcome=None)


def test_a_build_terminal_never_starts_a_coding_tool_in_a_sealed_rooms_copy(tmp_path):
    """Review of 29-e: the Launch catalog (the Launch menu, "with Iron
    Jarvis's tools", the next account, Build › Code's Open in terminal: all
    through ``launch_pane``) refuses a coding tool in a sealed copy or a
    folder inside one, before any terminal is made — the other door beside
    ``service._ensure_process``."""
    from fastapi import HTTPException

    from iron_jarvis.daemon.routes.terminals import launch_pane
    from iron_jarvis.daemon.schemas import TerminalLaunch

    wt = _sealed_copy(tmp_path)
    terms = _FakeTerminals()
    platform = SimpleNamespace(terminals=terms)
    # Not sealed yet: Claude Code is started there (the control).
    launch_pane(platform, TerminalLaunch(cli="claude", cwd=str(wt)))
    assert len(terms.made) == 1
    R.mark_sealed(wt)
    for cli, label in (("claude", "Claude Code"), ("codex", "Codex")):
        for folder in (wt, wt / "sub"):
            with pytest.raises(HTTPException) as got:
                launch_pane(platform, TerminalLaunch(cli=cli, cwd=str(folder)))
            assert got.value.status_code == 409
            assert got.value.detail == W.SEALED_COPY.format(label=label)
            with pytest.raises(HTTPException):  # "with Iron Jarvis's tools" and the next account
                launch_pane(platform, TerminalLaunch(cli=cli, cwd=str(folder)), tools={"memory": True},
                            command=f"{cli} --resume x")
    assert len(terms.made) == 1  # nothing made in the sealed copy


class _FakePane:
    """A terminal already open in a folder (nothing spawned)."""

    def __init__(self, cwd: Path) -> None:
        self.id, self.cwd = "term-7", str(cwd)
        self.agent_cli = self.resume_cli = self.pane_name = self.setup_job = None
        self.pane_env_extra = None

    def info(self) -> dict:
        return {"id": self.id, "cwd": self.cwd, "agent_cli": self.agent_cli, "resume_cli": self.resume_cli}


class _FakeTerminalsWithPane(_FakeTerminals):
    def __init__(self, pane: "_FakePane") -> None:
        super().__init__()
        self.pane = pane

    def get(self, pid):
        return self.pane if pid == self.pane.id else None

    def snapshot(self) -> None:
        pass

    def create(self, **kw):
        self.made.append(kw)
        return SimpleNamespace(info=lambda: {"id": "term-new", "cwd": kw.get("cwd")})


@pytest.mark.asyncio
async def test_no_door_of_a_build_terminal_starts_a_coding_tool_in_a_sealed_rooms_copy(app, tmp_path):
    """H-39 (29-e's gap): besides the Launch catalog, a Build terminal starts
    a coding tool when it is MADE with one named (``POST /terminals``
    ``agent_cli`` or ``recipe``) and from the pane's own Launch menu and
    Resume, which now tell the daemon what they are about to type
    (``PATCH /terminals/{id}`` ``agent_cli``) and type it only on a yes. In a
    sealed room's copy each is refused in the catalog's own words and
    nothing is made or recorded; the same press in the folder before it was
    sealed goes through (the control)."""
    wt = _sealed_copy(tmp_path)
    pane = _FakePane(wt / "sub")
    terms = _FakeTerminalsWithPane(pane)
    app.state.platform.terminals = terms
    c = client(app)
    try:
        # The control: not sealed yet.
        r = await c.post("/terminals", json={"cwd": str(wt), "agent_cli": "claude"})
        assert r.status_code == 200, r.text
        r = await c.patch(f"/terminals/{pane.id}", json={"agent_cli": "codex"})
        assert r.status_code == 200 and pane.agent_cli == "codex", r.text
        pane.agent_cli = None
        R.mark_sealed(wt)
        for body, label in (({"cwd": str(wt), "agent_cli": "claude"}, "Claude Code"),
                            ({"cwd": str(wt / "sub"), "agent_cli": "codex"}, "Codex"),
                            ({"cwd": str(wt), "recipe": "claude"}, "Claude Code")):
            r = await c.post("/terminals", json=body)
            assert r.status_code == 409, (body, r.text)
            assert r.json()["detail"] == W.SEALED_COPY.format(label=label), r.text
        assert len(terms.made) == 1  # nothing made in the sealed copy
        for cli, label in (("codex", "Codex"), ("claude", "Claude Code")):
            r = await c.patch(f"/terminals/{pane.id}", json={"agent_cli": cli, "resume_cli": ""})
            assert r.status_code == 409 and r.json()["detail"] == W.SEALED_COPY.format(label=label), r.text
        assert pane.agent_cli is None and pane.resume_cli is None  # nothing recorded
        # A plain terminal, a rename and clearing the tool stay open there.
        assert (await c.post("/terminals", json={"cwd": str(wt)})).status_code == 200
        assert (await c.patch(f"/terminals/{pane.id}", json={"name": "notes"})).status_code == 200
        assert (await c.patch(f"/terminals/{pane.id}", json={"agent_cli": ""})).status_code == 200
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_open_in_terminal_refuses_a_session_in_a_sealed_rooms_copy(app, tmp_path, monkeypatch):
    """Build › Code's Open in terminal for a session whose folder is a sealed
    copy: refused in the same words BEFORE the tool is stopped or a terminal
    is asked for (``launch_pane``, which refuses it too, is never reached)."""
    from iron_jarvis.daemon.routes import terminals as TR
    from iron_jarvis.hosted import store as HSTORE

    asked: list = []
    monkeypatch.setattr(TR, "launch_pane", lambda *a, **k: asked.append(a) or (_ for _ in ()).throw(
        AssertionError("a terminal was asked for")))

    wt = _sealed_copy(tmp_path)
    R.mark_sealed(wt)
    platform = app.state.platform
    row = HSTORE.create(platform.engine, harness="claude-code", folder=str(wt), title="t",
                        harness_session_id="0b0c4c3e-1d1a-4f6e-9a39-6f2d0c7b5a11")
    c = client(app)
    try:
        r = await c.post(f"/build/app/sessions/{row.id}/open-terminal")
        assert r.status_code == 409, r.text
        assert W.SEALED_COPY.format(label="Claude Code") in r.text.replace("\\u203a", "›")
        assert not [i for i in platform.terminals.list() if i.get("alive")] and asked == []
    finally:
        await stop_all(app)
        await c.aclose()


async def _last_error(c, sid: str) -> str:
    v = (await c.get(f"/build/app/sessions/{sid}")).json()
    said = [e.get("text") or e.get("title") or "" for e in v["events"] if e.get("type") in ("error", "notice")]
    said.append(str(v["session"].get("last_error") or ""))
    return " ".join(said) if any(said) else ""


def test_claude_codes_command_list_is_never_read_in_a_sealed_copy(tmp_path):
    from iron_jarvis.hosted import claude_catalog as CCAT

    wt = _sealed_copy(tmp_path)
    asked: list[int] = []
    CCAT._refresh(tmp_path / "home", lambda: asked.append(1) or None, str(wt))
    assert asked == [1]  # not sealed: the program is looked up
    R.mark_sealed(wt)
    CCAT._refresh(tmp_path / "home", lambda: asked.append(2) or None, str(wt / "sub"))
    assert asked == [1]


# --------------------------------------------------------------------------- #
# chat
# --------------------------------------------------------------------------- #

QUESTIONS = [
    "does my Codex session run in a sandbox?",
    "is Claude Code sandboxed here?",
    "what protection does Codex report?",
    "can my coding tool reach other files?",
    "is the Codex session sealed?",
    "does codex have network access in that session?",
    "is my coding session in Build confined to the folder?",
]
NEAR_MISSES = [
    "how do I seal a jar of jam",
    "what protection plan comes with my phone",
    "run the tests in the shop folder",
    "is the sandbox at the park open",
    "turn on the sealed room for this folder",
]


@pytest.fixture(scope="module")
def d(tmp_path_factory):
    a = create_app(str(tmp_path_factory.mktemp("tools") / "home"))
    return SimpleNamespace(platform=a.state.platform)


def test_a_question_arms_the_reader_in_both_lanes_and_a_near_miss_does_not(d):
    from iron_jarvis.daemon import chat_turn as CT
    from tests.test_records_projects_v14350 import _lanes

    bad = []
    for text in QUESTIONS:
        _armed, ask = _lanes(d, text)
        if "coding_tool_protection" not in set(ask):
            bad.append(("stream lane", text))
        if "coding_tool_protection" not in CT.post_record_tools(d, text, []):
            bad.append(("POST lane", text))
    for text in NEAR_MISSES:
        armed, ask = _lanes(d, text)
        if "coding_tool_protection" in set(armed) | set(ask) | set(CT.post_record_tools(d, text, [])):
            bad.append(("near miss", text))
    assert bad == []


def test_its_tier_is_allow_in_every_table():
    assert RBD.TIERS["coding_tool_protection"] == "allow"
    assert RR.RECORD_TOOL_TIERS["coding_tool_protection"] == "allow"
    assert default_permissions()["coding_tool_protection"] == "allow"
    assert "coding_tool_protection" in RBD.READERS


def test_a_session_is_named_by_its_tool_inside_other_words():
    rows = [SimpleNamespace(id="a", harness="claude-code", title="Pipeline fix"),
            SimpleNamespace(id="b", harness="codex", title="Cart"),
            SimpleNamespace(id="c", harness="pi", title="Docs")]
    pick = lambda ref: [r.id for r in RBD.matching_rows(rows, ref)]  # noqa: E731
    assert pick("Codex") == ["b"] and pick("my Codex session") == ["b"]
    assert pick("the Claude Code one") == ["a"] and pick("Pi's session") == ["c"]
    assert pick("pipeline") == ["a"]  # a word of a title, never Pi inside "pipeline"
    assert pick("a") == ["a"] and pick("") == ["a", "b", "c"] and pick("nothing like it") == []


@pytest.mark.asyncio
async def test_chat_says_the_same_words_from_the_same_record(app, work, tmp_path, monkeypatch):
    s, o, _log = await _overview_after_a_turn(
        app, work, tmp_path, monkeypatch, _scenario_with(tmp_path, {"type": "readOnly", "networkAccess": False}))
    tool = next(t for t in RBD.build_record_tools(app.state.platform) if t.name == "coding_tool_protection")
    got = await tool.execute({"session": "Codex"}, SimpleNamespace(session_id="chat-1"))
    assert got.ok, got.error
    assert o["protection"]["line"] in got.output
    assert o["protection"]["sealed_room"] in got.output
    assert got.data["session"] == s["id"] and got.data["known"] is True
    # the tool's name inside other words names it too (review of 29-e)
    loose = await tool.execute({"session": "my Codex session"}, SimpleNamespace(session_id="chat-1"))
    assert loose.ok and loose.data["session"] == s["id"], loose.error
    # the same matching for coding_reply_check's reader (one function)
    assert RBD.newest_check(app.state.platform, "my Codex session")[0].id == s["id"]
    none = await tool.execute({"session": "no such words anywhere"}, SimpleNamespace(session_id="chat-1"))
    assert none.ok is False and "no Build › Code session" in none.error
