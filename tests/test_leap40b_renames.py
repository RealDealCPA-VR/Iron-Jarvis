"""Next leaps 40-b, review 7: a record a reply RENAMED, under BOTH names.

A rename is the only change that moves a record's key. Of the kinds a reply
can rename, a workflow is the only one keyed by its NAME
(``workflow_update`` ``new_name``): its Undo writes the OLD name, so it is
judged under both names (``settings/records._refuse_changed_since``,
``records._rename_moves_key``) and never writes over a workflow that holds
the old name again (``records.restore_workflow`` refuses the same at the
write). Every other kind a reply can rename keeps its id, so its Undo
writes the old name onto that one record and never onto another one:

=========  =========================================  ============================
kind       renamed by a reply                         keyed by
=========  =========================================  ============================
workflow   ``workflow_update`` ``new_name``           its name (the key moves)
project    ``project_update`` ``new_name``            its id
goal       ``goal_update`` ``text``                   its id
persona    ``persona_update`` ``title``               its slug
client     ``client_update`` ``rename``               its id (and the store refuses
                                                      a name another client holds)
=========  =========================================  ============================

For each: the three outcomes (put back, already as it was before, refused;
a client keeps its own older check, with no "already" yet, a later release)
with the old and the new name checked, through the real stream lane (a
scripted model, never the demo), the pages' own routes and the real Undo
(``POST /undo/{id}`` and Undo all, ``POST /changes/undo``).
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.settings import records as R
from iron_jarvis.workflows.store import WorkflowStore
from tests.test_leap40b_turn_changes import _app
from tests.test_leap40b_undo_rules import MOVED, MOVED_REASON, _no_retired, _record_rows, _reply, _undo_all

OLD, NEW = "Weekly tidy", "Weekly sweep"
TAKEN_REASON = f"a workflow named “{OLD}” is there now, and putting this one back would write over it"
TAKEN_WORDS = (
    f"A workflow named “{OLD}” is there now, so putting this one back under that name would write over it: "
    "it is left as it is."
)


def _wf_app(tmp_path):
    app, p, _ws = _app(tmp_path)
    store = WorkflowStore(p.engine)
    store.save(OLD, [{"kind": "notify", "message": "tidy the folder"}], "first words")
    return app, p, store


def _rename_reply(app, **extra) -> dict:
    _reply(app, "turn-rename", [("workflow_update", {"name": OLD, "new_name": NEW, **extra})],
           ["workflow_update"], words="rename my weekly tidy to weekly sweep")
    (row,) = _record_rows(TestClient(app), "turn-rename")
    return row


def _wf(store, name):
    rec = store.get(name)
    return None if rec is None else (rec.description, json.loads(rec.steps_json or "[]"))


def _single(client, row) -> "tuple[int, str]":
    """The single Undo: its status and its words (the 409's ``detail``, or
    what the Undo said it did, ``output``)."""
    r = client.post(f"/undo/{row['id']}")
    body = r.json()
    return r.status_code, str(body["detail"] if r.status_code != 200 else body["output"])


# --------------------------------------------------------------------------- #
# Workflow: the key moves.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("press", ["all", "single"])
def test_a_renamed_workflow_left_as_the_reply_left_it_goes_back_to_its_old_name(tmp_path, press):
    """Outcome 1: the new name as the reply left it, nothing under the old."""
    app, p, store = _wf_app(tmp_path)
    row = _rename_reply(app, description="second words")
    client = TestClient(app)
    if press == "all":
        body = _undo_all(client, [row["id"]])
        assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
        assert body["reverted"][0].get("already") is not True and "1 record put back" in body["words"], body
    else:
        code, words = _single(client, row)
        assert code == 200, words
    assert _wf(store, OLD) == ("first words", [{"kind": "notify", "message": "tidy the folder"}])
    assert store.get(NEW) is None, "never two copies"


@pytest.mark.parametrize("press", ["all", "single"])
def test_a_renamed_workflow_renamed_back_as_it_was_is_already_as_before(tmp_path, press):
    """Outcome 2 is under the OLD name only: the person renamed it back on
    the Workflows page and nothing else differs. Nothing is written."""
    app, p, store = _wf_app(tmp_path)
    row = _rename_reply(app)
    client = TestClient(app)
    assert client.patch(f"/workflows/{NEW}", json={"new_name": OLD}).status_code == 200
    if press == "all":
        body = _undo_all(client, [row["id"]])
        assert body["skipped"] == [] and body["reverted"][0].get("already") is True, body
        assert body["words"].startswith("Already as it was before, so nothing needed writing:"), body["words"]
        assert OLD in body["words"], body["words"]
    else:
        code, words = _single(client, row)
        assert code == 200 and R.ALREADY_WORDS in words and OLD in words, words
    assert _wf(store, OLD) == ("first words", [{"kind": "notify", "message": "tidy the folder"}])
    assert store.get(NEW) is None


@pytest.mark.parametrize("press", ["all", "single"])
def test_a_renamed_workflow_still_under_its_new_name_is_never_already_as_before(tmp_path, press):
    """Review 7, finding 1: the person sets its words back under the NEW
    name. Its fields read as before, but it still carries the reply's name:
    never "already as it was before" (that would mark the rename undone and
    lose its Undo). Outcome 3: refused, nothing written, still offered."""
    app, p, store = _wf_app(tmp_path)
    row = _rename_reply(app, description="second words")
    client = TestClient(app)
    assert client.patch(f"/workflows/{NEW}", json={"description": "first words"}).status_code == 200
    if press == "all":
        body = _undo_all(client, [row["id"]])
        assert body["reverted"] == [] and [s["id"] for s in body["skipped"]] == [row["id"]], body
        assert body["skipped"][0]["reason"] == MOVED_REASON, body
        assert "Already as it was before" not in body["words"], body["words"]
    else:
        code, words = _single(client, row)
        assert code == 409 and words == f"The workflow “{NEW}” {MOVED}.", words
    _no_retired(json.dumps(_record_rows(client, "turn-rename")))
    assert store.get(OLD) is None and _wf(store, NEW)[0] == "first words", "nothing written"
    assert [x["state"] for x in _record_rows(client, "turn-rename")] == ["can"], "still offered"


@pytest.mark.parametrize("press", ["all", "single"])
def test_a_workflow_saved_under_the_old_name_since_is_never_written_over(tmp_path, press):
    """Review 7, finding 2: the person saves a NEW workflow under the old
    name on the Workflows page; the reply's renamed one is untouched. The
    Undo would write over the person's: refused by the old name, nothing
    written, both stay as they are, and the row is still offered."""
    app, p, store = _wf_app(tmp_path)
    row = _rename_reply(app)
    client = TestClient(app)
    mine = [{"kind": "notify", "message": "the person's own step"}]
    r = client.post("/workflows", json={"name": OLD, "description": "the person's own", "steps": mine})
    assert r.status_code == 200, r.text
    if press == "all":
        body = _undo_all(client, [row["id"]])
        assert body["reverted"] == [] and [s["reason"] for s in body["skipped"]] == [TAKEN_REASON], body
        assert "record put back" not in body["words"] and body["words"].count("Not put back:") == 1, body
    else:
        code, words = _single(client, row)
        assert code == 409 and words == TAKEN_WORDS, words
    assert _wf(store, OLD) == ("the person's own", mine), "the person's workflow is never written over"
    assert _wf(store, NEW) == ("first words", [{"kind": "notify", "message": "tidy the folder"}])
    assert [x["state"] for x in _record_rows(client, "turn-rename")] == ["can"], "still offered"


def test_a_workflow_renamed_back_and_changed_is_refused_by_its_old_name(tmp_path):
    """The person renamed it back AND changed its words: under the old name,
    not as before. Refused (it would write over those words)."""
    app, p, store = _wf_app(tmp_path)
    row = _rename_reply(app)
    client = TestClient(app)
    assert client.patch(f"/workflows/{NEW}", json={"new_name": OLD, "description": "the person's"}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and [s["reason"] for s in body["skipped"]] == [TAKEN_REASON], body
    code, words = _single(client, row)
    assert code == 409 and words == TAKEN_WORDS, words
    assert _wf(store, OLD)[0] == "the person's" and store.get(NEW) is None


def test_the_write_itself_refuses_an_old_name_taken_for_a_row_with_no_fingerprint(tmp_path):
    """A row that kept no ``left`` (before 40-b, or a fill that failed) is
    outside the three outcomes, and its write still never goes over a
    workflow under the old name (``restore_workflow``)."""
    app, p, store = _wf_app(tmp_path)
    store.patch(OLD, new_name=NEW)
    store.save(OLD, [{"kind": "notify", "message": "mine"}], "the person's own")
    desc = {"record": "workflow", "name": OLD, "now": NEW,
            "prior": {"name": OLD, "description": "first words", "steps": [], "project_id": ""}}
    with pytest.raises(R.RecordRefused) as exc:
        R.restore(p, desc)
    assert str(exc.value) == TAKEN_WORDS and exc.value.reason == TAKEN_REASON
    assert _wf(store, OLD) == ("the person's own", [{"kind": "notify", "message": "mine"}])
    assert store.get(NEW) is not None


# --------------------------------------------------------------------------- #
# The kinds keyed by an id: a rename never moves the key, so the Undo writes
# the old name onto that one record only, never onto one made since.
# --------------------------------------------------------------------------- #


def _project(client, pid):
    return next(x for x in client.get("/projects").json()["projects"] if x["id"] == pid)


def _project_names(client):
    return sorted(x["name"] for x in client.get("/projects").json()["projects"])


@pytest.mark.parametrize("since", ["untouched", "renamed_back", "renamed_again", "old_name_taken"])
def test_a_project_a_reply_renamed_under_both_names(tmp_path, since):
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    pid = client.post("/projects", json={"name": "Harbor site"}).json()["id"]
    _reply(app, "turn-project", [("project_update", {"project": "Harbor site", "new_name": "Harbor build"})],
           ["project_update"], words="rename the Harbor site project to Harbor build")
    assert _project(client, pid)["name"] == "Harbor build"
    (row,) = _record_rows(client, "turn-project")
    other = ""
    if since == "renamed_back":
        assert client.patch(f"/projects/{pid}", json={"name": "Harbor site"}).status_code == 200
    elif since == "renamed_again":
        assert client.patch(f"/projects/{pid}", json={"name": "Harbor yard"}).status_code == 200
    elif since == "old_name_taken":
        other = client.post("/projects", json={"name": "Harbor site"}).json()["id"]
    code, words = _single(client, row)
    if since == "renamed_again":
        assert code == 409, words  # refused: nothing written
        assert _project(client, pid)["name"] == "Harbor yard"
        return
    assert code == 200, words
    if since == "renamed_back":
        assert "already" in words, words  # nothing needed writing
    assert _project(client, pid)["name"] == "Harbor site"
    if other:
        assert _project(client, other)["name"] == "Harbor site", "the project made since is its own record"
        assert _project_names(client) == ["Harbor site", "Harbor site"]


def _goal_text(p, gid):
    return p.intent.get_goal(gid).text


@pytest.mark.parametrize("since", ["untouched", "renamed_back", "renamed_again", "old_name_taken"])
def test_a_standing_goal_a_reply_reworded_under_both_names(tmp_path, since):
    """A standing goal's words are its name; it is keyed by its id."""
    app, p, _ws = _app(tmp_path)
    gid = p.intent.add_goal("Answer every supplier within a day").id
    _reply(app, "turn-goal", [("goal_update", {"goal": gid, "text": "Answer every supplier within an hour"})],
           ["goal_update"], words="reword my supplier goal to within an hour")
    assert _goal_text(p, gid) == "Answer every supplier within an hour"
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-goal")
    other = ""
    if since == "renamed_back":
        p.intent.update_goal(gid, text="Answer every supplier within a day")
    elif since == "renamed_again":
        p.intent.update_goal(gid, text="Answer every supplier the same day")
    elif since == "old_name_taken":
        other = p.intent.add_goal("Answer every supplier within a day").id
    code, words = _single(client, row)
    if since == "renamed_again":
        assert code == 409 and words.endswith(f"{MOVED}."), words
        assert _goal_text(p, gid) == "Answer every supplier the same day", "nothing written"
        return
    assert code == 200, words
    if since == "renamed_back":
        assert R.ALREADY_WORDS in words, words
    assert _goal_text(p, gid) == "Answer every supplier within a day"
    if other:
        assert _goal_text(p, other) == "Answer every supplier within a day", "the goal made since is its own"


def _persona(client, slug):
    return next(x for x in client.get("/chat/personas").json()["personas"] if x.get("name") == slug)


@pytest.mark.parametrize("since", ["untouched", "renamed_back", "renamed_again", "old_name_taken"])
def test_a_persona_a_reply_retitled_under_both_names(tmp_path, since):
    """A persona's title is the name it shows; it is keyed by its slug."""
    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    r = client.post("/chat/personas", json={"name": "Plain editor", "title": "Plain editor",
                                            "prompt": "Edit for plain words."})
    assert r.status_code == 200, r.text
    slug = r.json().get("name") or "plain-editor"
    _reply(app, "turn-persona", [("persona_update", {"persona": slug, "title": "Short editor"})],
           ["persona_update"], words="retitle my plain editor persona to Short editor")
    assert _persona(client, slug)["title"] == "Short editor"
    (row,) = _record_rows(client, "turn-persona")
    other = ""
    if since == "renamed_back":
        assert client.put(f"/chat/personas/{slug}", json={"title": "Plain editor",
                                                          "prompt": "Edit for plain words."}).status_code == 200
    elif since == "renamed_again":
        assert client.put(f"/chat/personas/{slug}", json={"title": "Tight editor",
                                                          "prompt": "Edit for plain words."}).status_code == 200
    elif since == "old_name_taken":
        made = client.post("/chat/personas", json={"name": "Plain editor two", "title": "Plain editor",
                                                   "prompt": "Another one."})
        assert made.status_code == 200, made.text
        other = made.json().get("name") or ""
    code, words = _single(client, row)
    if since == "renamed_again":
        assert code == 409, words
        assert _persona(client, slug)["title"] == "Tight editor", "nothing written"
        return
    assert code == 200, words
    if since == "renamed_back":
        assert "already" in words, words
    assert _persona(client, slug)["title"] == "Plain editor"
    if other:
        assert _persona(client, other)["title"] == "Plain editor"
        assert _persona(client, other)["prompt"] == "Another one.", "the persona made since is its own"


def _client_rename(app, tmp_path):
    """A client made on this PC, then renamed by ``client_update`` through
    the real registry (its own record of the call, as a reply's), inside the
    turn's wall and the owner's words. Returns ``(client id, action id)``."""
    import asyncio

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation
    from iron_jarvis.settings import records_clients as RC
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap import clients as C
    from iron_jarvis.workmap.clients import store as S
    from iron_jarvis.workmap.clients import wall as W

    p = app.state.platform
    folder = tmp_path / "Harbor Bakery"
    folder.mkdir()
    cid = S.create(p, folder=str(folder), name="Harbor Bakery")["client"]["id"]
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine, thread_id="chat_t1")

    async def go():
        with W.turn_scope(C.NO_CLIENT), RC.owner_words_scope("rename the client Harbor Bakery to Harbor Bakes"):
            return await p.registry.invoke(
                "client_update", {"client": "Harbor Bakery", "rename": "Harbor Bakes"}, ctx, p.permissions,
                agent_overrides={"client_update": "allow"}, session_allow={"client_update"},
            )

    res = asyncio.run(go())
    assert res.ok is True, res.error
    with session_scope(p.engine) as db:
        (aid,) = [i.id for i in db.exec(select(ToolInvocation).where(ToolInvocation.tool == "client_update"))]
    return cid, aid


@pytest.mark.parametrize("since", ["untouched", "renamed_back", "renamed_again", "old_name_taken"])
def test_a_client_a_reply_renamed_under_both_names(tmp_path, since):
    """A client is keyed by its id, and the store refuses a name another
    client holds. Its Undo keeps its own older check (a later release brings
    it to the three outcomes): put back when untouched; anything changed
    since, a rename back included, is refused and nothing is written (no
    "already as it was before" for this kind yet); the old name stays this
    client's own, so no other client can hold it."""
    from iron_jarvis.workmap.clients import store as S

    app, p, _ws = _app(tmp_path)
    client = TestClient(app)
    cid, aid = _client_rename(app, tmp_path)

    from iron_jarvis.settings.records_clients import snap_client

    def name(c=cid):
        return snap_client(p, c)["name"]

    assert name() == "Harbor Bakes"
    other = ""
    if since == "renamed_back":
        assert client.patch(f"/clients/{cid}", json={"name": "Harbor Bakery"}).status_code == 200
    elif since == "renamed_again":
        assert client.patch(f"/clients/{cid}", json={"name": "Harbor Breads"}).status_code == 200
    elif since == "old_name_taken":
        there = tmp_path / "Second Harbor"
        there.mkdir()
        other = S.create(p, folder=str(there), name="Harbor Bakery")["client"]["id"]
    r = client.post(f"/undo/{aid}")
    if since == "untouched":
        assert r.status_code == 200, r.text
        assert name() == "Harbor Bakery"
        return
    if since in ("renamed_back", "renamed_again"):
        assert r.status_code == 409, r.text
        assert name() == ("Harbor Bakery" if since == "renamed_back" else "Harbor Breads"), "nothing written"
        return
    # The old name cannot go to another client: the store keeps it as this
    # client's own (a client made under it is this one again, with a second
    # folder), so the Undo is refused and nothing is written.
    assert other == cid, (other, cid)
    assert r.status_code == 409, r.text
    assert name() == "Harbor Bakes", "nothing written"
