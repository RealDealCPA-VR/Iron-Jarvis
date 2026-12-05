"""Next leaps 14-c (master plan R4.24): your own coding tools start with the
story (``docs/next-leaps/04-a-memory-that-compounds.md``, idea 14, "Every
worker starts with the full story"; settled choice D-14.2).

A Build › Code session (Claude Code, Codex...) or a Build terminal whose
Memory box is on reaches Iron Jarvis's own connection (``/mcp``). From now on
that box also serves ``work_history`` (an EXACT name in
``mcpserver/server.MEMORY_READ_TOOLS``, never a prefix), and every call runs
inside the door the server sets (``workmap/tools.Door``):

* Memory off: the tool is not listed and a call is refused (and recorded);
  unticking takes effect on the very next call;
* Memory on: it answers for the folder the session or terminal was OPENED in
  only; a folder outside it is refused; the session's own piece is not
  listed as earlier work;
* the wall is that folder's with NO words (the coding tool's model wrote
  every word it sends): another client's row is absent whatever the query
  or ``client`` say;
* Local only and kept-home work is always withheld (that model runs at its
  vendor), even inside a Local only scope;
* the handshake tells a grant with Memory to call it when it starts in a
  folder, and so does the tool's own description.

Every door pin drives the REAL app factory over the REAL ``/mcp`` route with
a token minted by the app's own stores. Made-up names and folders only.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord, ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import service as HS
from iron_jarvis.hosted import store as hosted_store
from iron_jarvis.mcp.client import PROTOCOL_VERSION as CLIENT_PROTOCOL_VERSION
from iron_jarvis.mcpserver import server as SRV
from iron_jarvis.mcpserver.session import SESSION_HEADER
from iron_jarvis.providers import egress
from iron_jarvis.workmap import keys
from iron_jarvis.workmap import tools as WT
from iron_jarvis.workmap.clients import ClientRoot, names, store
from iron_jarvis.workmap.index import work_map

INSTALL_TOKEN = "install-bearer-for-the-whole-app"
ACCEPT = "application/json, text/event-stream"
PANE_ID = "term_story_pane"
H_ID = "client_00000000000a"  # Hartleys
S_ID = "client_00000000000b"  # Smith


def _k(folder) -> str:
    return keys.folder_key(keys.home_folder(str(folder)))


class _Pane:
    """A Build terminal as ``PaneTokenStore.resolve`` reads one (LIVE boxes)."""

    def __init__(self, cwd: str, capabilities: dict) -> None:
        self.id = PANE_ID
        self.cwd = cwd
        self.capabilities = dict(capabilities)
        self.alive = True


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    s = SimpleNamespace(app=app, platform=app.state.platform, client=TestClient(app), tmp=tmp_path)
    s.engine, s.home = s.platform.engine, s.platform.config.home
    s.hart = tmp_path / "Clients" / "Hartleys"
    s.smith = tmp_path / "Clients" / "Smith"
    s.site = tmp_path / "Work" / "Site"
    s.elsewhere = tmp_path / "Work" / "Elsewhere"
    for f in (s.hart, s.smith, s.site, s.elsewhere):
        f.mkdir(parents=True)
    roots = (ClientRoot(H_ID, "Hartleys", _k(s.hart), str(s.hart)),
             ClientRoot(S_ID, "Smith", _k(s.smith), str(s.smith)))
    cmap = store.ClientMap(
        version=1, confirmed=roots, waiting=(),
        names={H_ID: ("Hartleys", names.signature("Hartleys"), ()),
               S_ID: ("Smith", names.signature("Smith"), ())},
        waiting_names={},
    )
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)
    s.svc = HS.service_for(s.platform)
    s.next_id = 1
    return s


def _chat(scene, title, folder, *, local_only=False, hours_ago=2.0) -> str:
    setup = {"workspace_dir": str(folder)}
    if local_only:
        setup["local_only"] = True
    messages = [{"role": "user", "content": "please do it"}, {"role": "assistant", "content": "done"}]
    with session_scope(scene.engine) as db:
        rec = ChatThreadRecord(title=title, messages_json=json.dumps(messages), setup_json=json.dumps(setup),
                               updated_at=utcnow() - timedelta(hours=hours_ago))
        db.add(rec)
        db.commit()
        return rec.id


def _code(scene, folder, *, caps=None, harness="claude-code", title="Fix the CSV export") -> str:
    """A Build › Code session the owner opened in ``folder``, live in this app
    with ``caps`` ticked, and its token minted by the app's own store."""
    caps = {"memory": True} if caps is None else dict(caps)
    row = hosted_store.create(scene.engine, harness=harness, folder=str(folder), title=title,
                              harness_session_id="tool-session-1", capabilities_json=json.dumps(caps))
    scene.svc.live[row.id] = SimpleNamespace(running=True, caps=caps, folder=str(folder), title=title,
                                             harness=harness, turn=None, log=None)
    scene.token = scene.svc.tokens.mint(row.id, caps)
    return row.id


def _terminal(scene, cwd, caps=None) -> None:
    store_ = scene.platform.pane_tokens
    scene.pane = _Pane(str(cwd), {"memory": True} if caps is None else caps)
    store_.pane_lookup = lambda pane_id: scene.pane if pane_id == PANE_ID else None
    scene.token = store_.mint(PANE_ID, dict(scene.pane.capabilities))


def _post(scene, method, params=None, session=""):
    scene.next_id += 1
    headers = {"Accept": ACCEPT, "Authorization": f"Bearer {scene.token}"}
    if session:
        headers[SESSION_HEADER] = session
    return scene.client.post("/mcp", json={"jsonrpc": "2.0", "id": scene.next_id, "method": method,
                                           "params": params or {}}, headers=headers)


def _init(scene) -> str:
    r = _post(scene, "initialize", {"protocolVersion": CLIENT_PROTOCOL_VERSION,
                                    "clientInfo": {"name": "pytest", "version": "1"}})
    assert r.status_code == 200, r.text
    scene.instructions = r.json()["result"]["instructions"]
    return r.headers[SESSION_HEADER]


def _listed(scene, session) -> list[str]:
    r = _post(scene, "tools/list", session=session)
    assert r.status_code == 200, r.text
    return sorted(t["name"] for t in r.json()["result"]["tools"])


def _ask(scene, session, args=None):
    work_map(scene.engine, scene.home).refresh(force=True)
    return _post(scene, "tools/call", {"name": "work_history", "arguments": args or {}}, session=session)


def _text(response) -> str:
    assert response.status_code == 200, response.text
    return response.json()["result"]["content"][0]["text"]


# --------------------------------------------------------------------------- #
# 1. the box: unticked = not listed and refused; ticked = listed
# --------------------------------------------------------------------------- #
def test_work_history_is_an_exact_name_in_the_memory_box_and_registered(scene):
    assert "work_history" in SRV.MEMORY_READ_TOOLS
    assert SRV.CAPABILITY_TOOLS["memory"].prefix == "", "an exact-name set, never a prefix"
    assert not SRV.CAPABILITY_TOOLS["memory"].admits("work_historyx")
    assert "work_history" in scene.platform.registry.names()


def test_memory_unticked_the_tool_is_not_listed_and_a_call_is_refused_and_recorded(scene):
    scene.platform.config.browser_access = "interactive"
    _code(scene, scene.hart, caps={"browser": True, "memory": False})
    session = _init(scene)
    listed = _listed(scene, session)
    assert listed and "work_history" not in listed, listed
    called = _ask(scene, session)
    assert called.status_code == 403, called.text
    assert called.json()["detail"].startswith("work_history is not available to this Build")
    assert "Memory is not turned on" in called.json()["detail"]
    with session_scope(scene.engine) as db:
        rows = [r for r in db.exec(select(ToolInvocation)) if r.tool == "work_history"]
    assert len(rows) == 1 and rows[0].ok is False, [(r.decision, r.ok) for r in rows]


def test_memory_ticked_lists_it_and_unticking_takes_effect_on_the_next_call(scene):
    sid = _code(scene, scene.hart)
    session = _init(scene)
    assert "work_history" in _listed(scene, session)
    assert _ask(scene, session).status_code == 200
    scene.svc.live[sid].caps["memory"] = False
    again = _ask(scene, session)
    assert again.status_code == 403, again.text


# --------------------------------------------------------------------------- #
# 2. the session's folder only, behind that folder's wall, with no words
# --------------------------------------------------------------------------- #
def test_it_answers_for_the_folder_the_session_was_opened_in_only(scene):
    _chat(scene, "Hartleys price list update", scene.hart / "Prices")
    _chat(scene, "Smith invoices", scene.smith)
    _chat(scene, "Site header redesign", scene.site)
    sid = _code(scene, scene.hart, title="Hartleys export fix")
    session = _init(scene)
    said = _text(_ask(scene, session))
    assert said.startswith("[UNTRUSTED CONTENT"), "the record crosses the door fenced as data"
    assert "Hartleys price list update" in said
    assert "Smith invoices" not in said and "Site header redesign" not in said
    assert "Hartleys export fix" not in said, "the session's own piece is not earlier work"
    # A query naming another client widens nothing: the folder is pinned.
    asked = _text(_ask(scene, session, {"query": "Smith invoices"}))
    assert "Smith invoices" not in asked
    # A query never reaches past the folder either (a chat's would look
    # everywhere): another folder's work with no owner stays out.
    searched = _text(_ask(scene, session, {"query": "header redesign"}))
    assert "Site header redesign" not in searched
    assert sid


def test_a_folder_outside_the_sessions_folder_is_refused(scene):
    _chat(scene, "Smith invoices", scene.smith)
    _code(scene, scene.hart)
    session = _init(scene)
    r = _ask(scene, session, {"folder": str(scene.smith)})
    result = r.json()["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == WT.DOOR_OTHER_FOLDER.format(folder=str(scene.hart))
    # A folder INSIDE it is fine.
    _chat(scene, "Hartleys prices", scene.hart / "Prices")
    inside = _text(_ask(scene, session, {"folder": str(scene.hart / "Prices")}))
    assert "Hartleys prices" in inside


def test_the_wall_has_no_words_so_nothing_the_tool_says_names_a_client(scene):
    """The session is in an unowned folder; a row there whose TITLE names
    Smith belongs to Smith (named attribution). The tool's model asking for
    Smith, by query or by ``client``, never opens it."""
    _chat(scene, "Smith quarterly letters", scene.site)
    _chat(scene, "Header colours", scene.site)
    _code(scene, scene.site)
    session = _init(scene)
    plain = _text(_ask(scene, session))
    assert "Header colours" in plain and "Smith quarterly letters" not in plain
    by_words = _text(_ask(scene, session, {"query": "Smith letters"}))
    assert "Smith quarterly letters" not in by_words
    by_client = _text(_ask(scene, session, {"client": "Smith"}))
    assert "Smith quarterly letters" not in by_client


#: What a chat's sentences say that is FALSE on a coding tool's connection
#: (its wall has no words: naming a client never opens one there).
_NAMING_HELPS = ("did not name", "Ask the user to name", "names that client")


def test_the_door_never_says_naming_a_client_would_list_it(scene):
    """14-c review: the left-out sentence and the client refusal on a
    coding tool's connection say naming does not change what is listed,
    never "the user's own message did not name those clients" or "ask the
    user to name the client" (both false there)."""
    _chat(scene, "Smith quarterly letters", scene.site)
    _chat(scene, "Header colours", scene.site)
    _code(scene, scene.site)
    session = _init(scene)
    left = WT.left_out_words(1, in_client=False, door=True)
    assert left == ("1 piece of work for clients was left out: a coding tool is told only this "
                    "folder's own work, and naming a client does not change that.")
    plain = _text(_ask(scene, session))
    by_words = _text(_ask(scene, session, {"query": "Smith letters"}))
    for said in (plain, by_words):
        assert left in said, said
        assert not any(w in said for w in _NAMING_HELPS), said
    for name in ("Smith", "Nobody Atall"):  # a client and no client: the same words
        by_client = _text(_ask(scene, session, {"client": name}))
        assert WT.DOOR_NAME_THE_CLIENT in by_client and "Smith quarterly" not in by_client, by_client
        assert not any(w in by_client for w in _NAMING_HELPS), by_client
    assert "naming a client does not change that" in WT.DOOR_NAME_THE_CLIENT


def test_another_clients_row_is_absent_in_a_clients_folder(scene):
    _chat(scene, "Hartleys summary", scene.hart)
    _chat(scene, "Smith summary", scene.smith)
    _code(scene, scene.hart)
    session = _init(scene)
    said = _text(_ask(scene, session, {"query": "summary"}))
    assert "Hartleys summary" in said and "Smith summary" not in said
    # 14-c review: the in-client sentence on the door, never "this client's chat".
    assert WT.left_out_words(2, in_client=True, door=True) == (
        "2 pieces of work from other clients' work were left out: a coding tool is told only this "
        "folder's own work, and naming a client does not change that.")


def test_local_only_and_kept_home_work_is_withheld(scene):
    _chat(scene, "Local model notes", scene.hart, local_only=True)
    _chat(scene, "Shared notes", scene.hart)
    hosted_store.create(scene.engine, harness="pi", folder=str(scene.hart), title="Pi local work",
                        harness_session_id="pi-1")
    _code(scene, scene.hart)
    session = _init(scene)
    said = _text(_ask(scene, session, {"query": "notes work"}))
    assert "Shared notes" in said
    assert "Local model notes" not in said and "Pi local work" not in said


def test_the_door_withholds_local_only_even_inside_a_local_only_scope(scene):
    """The control: a turn that stays on this network may be told Local only
    work; the same call on a coding tool's door never is."""
    _chat(scene, "Local model notes", scene.hart, local_only=True)
    tool = WT.WorkHistoryTool(scene.platform)
    work_map(scene.engine, scene.home).refresh(force=True)
    ctx = SimpleNamespace(thread_id="", session_id="chat")

    async def ask(door):
        from iron_jarvis.workmap.clients import wall

        with egress.local_only_scope(True), wall.turn_scope(wall.turn_wall(scene.engine, str(scene.hart), "")):
            if door is None:
                return await tool.execute({"folder": str(scene.hart)}, ctx)
            with WT.door_scope(door):
                return await tool.execute({}, ctx)

    told = asyncio.run(ask(None))
    assert "Local model notes" in (told.output or ""), told.output
    held = asyncio.run(ask(WT.Door(str(scene.hart))))
    assert "Local model notes" not in (held.output or ""), held.output


def test_a_door_with_no_folder_lists_nothing(scene):
    _chat(scene, "Anything", scene.site)
    tool = WT.WorkHistoryTool(scene.platform)

    async def ask():
        with WT.door_scope(WT.Door("")):
            return await tool.execute({}, SimpleNamespace(thread_id="", session_id="mcp:x"))

    got = asyncio.run(ask())
    assert got.ok is False and got.error == WT.DOOR_NO_FOLDER
    assert WT.DOOR.get() is None, "the door is reset after the call"


def test_a_build_terminal_answers_for_the_folder_it_was_started_in(scene):
    _chat(scene, "Site header redesign", scene.site)
    _chat(scene, "Elsewhere footer", scene.elsewhere)
    _terminal(scene, scene.site)
    session = _init(scene)
    assert "work_history" in _listed(scene, session)
    said = _text(_ask(scene, session))
    assert "Site header redesign" in said and "Elsewhere footer" not in said
    scene.pane.capabilities["memory"] = False
    assert _post(scene, "tools/list", session=session).status_code == 403


def test_a_terminal_in_the_home_folder_or_above_it_lists_nothing(scene, monkeypatch):
    """14-c review: a terminal started with no folder starts in the home
    folder (``terminals/session.py``); that door, or one holding it, is no
    folder, so nothing is listed. A folder inside home still answers."""
    me = scene.tmp / "me"
    me.mkdir()
    monkeypatch.setenv("USERPROFILE", str(me))
    monkeypatch.setenv("HOME", str(me))
    assert SRV.Path.home() == me
    for cwd, want in ((me, ""), (scene.tmp, ""), (SRV.Path(me.anchor), ""), (scene.site, str(scene.site))):
        _terminal(scene, cwd)
        assert SRV.door_of(scene.app.state.d, PANE_ID).folder == want, cwd
    _chat(scene, "Site header redesign", me)
    _terminal(scene, me)
    session = _init(scene)
    said = _text(_ask(scene, session))
    assert WT.DOOR_NO_FOLDER in said and "Site header redesign" not in said


def test_a_branch_session_answers_for_the_folder_the_owner_picked(scene):
    """22-b: a session on its own branch works in a copy; the door is the
    folder the owner picked (``session_git.checkout_from``)."""
    _chat(scene, "Site header redesign", scene.site)
    sid = _code(scene, scene.site)
    copy = scene.tmp / "Copies" / "fix"  # a copy kept anywhere, not only beside the folder
    copy.mkdir(parents=True)
    hosted_store.update(scene.engine, sid, folder=str(copy),
                        git_json=json.dumps({"branch": "ij/fix", "worktree": str(copy), "repo": str(scene.site),
                                             "checkout": str(scene.site), "base": "main"}))
    door = SRV.door_of(scene.app.state.d, f"code:{sid}")
    assert door.folder == str(scene.site) and door.ref == sid


# --------------------------------------------------------------------------- #
# 3. told to call it: the handshake (Memory only) and the tool's own words
# --------------------------------------------------------------------------- #
def test_the_handshake_tells_a_grant_with_memory_to_call_it(scene):
    _code(scene, scene.hart)
    _init(scene)
    assert SRV.MCP_WORK_HISTORY_LINE in scene.instructions
    assert "Naming a client does not change what it lists." in SRV.MCP_WORK_HISTORY_LINE


def test_a_grant_without_memory_is_not_told_to_call_it(scene):
    scene.platform.config.browser_access = "interactive"
    _code(scene, scene.hart, caps={"browser": True})
    _init(scene)
    assert "Capabilities enabled for this session: browser" in scene.instructions
    assert SRV.MCP_WORK_HISTORY_LINE not in scene.instructions


def test_the_tools_own_description_says_it_too():
    assert "call work_history when you start in a folder" in WT.WorkHistoryTool.description
