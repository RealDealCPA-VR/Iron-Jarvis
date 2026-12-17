"""Next leaps 44-c: the draft appears in both (idea 44, master plan R5.36).

In Claude desktop the owner says "ask Jarvis what we decided for Hartley's
and draft the follow-up". The task runs in Iron Jarvis (44-a) and writes the
draft. The draft is a document in Iron Jarvis (Agent runs, and the work
record under that folder) and, when Hartley's is no client's, its TEXT goes
back to Claude desktop too; when it is a client's, Claude desktop gets the
link only. No new wall: 44-a's answer rule decides what travels, and it reads
the draft's text itself (``app_work.drafts`` -> ``_held(texts=...)``).

The app's chat, recorded by ``chat_record`` as before, names the task under
``tasks``; the work record links the run and the chat both ways
(``workmap/app_links``) on the Memory page, a piece of work and a client's
page.

Driven through the REAL app factory and the REAL ``POST /mcp`` door with a
scripted MCP client and a test key (the 44-a scene), a scripted model, the
real orchestrator, runtime, ledger and work record.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, SessionStatus
from iron_jarvis.mcpserver import app_work
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.workflows.models import WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workmap import outside, reported
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap.clients import store, wall
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import ReportedChat, WorkEntry
from tests.test_clients_wall_v1499 import make_map
from tests.test_jarvis_connector_v1528 import Door, _key
from tests.test_next_leaps_44a_app_tasks import (  # noqa: F401 - `scene` is a fixture
    CLAUDE,
    H_ID,
    McpApp,
    _door,
    _script,
    _switch,
    _task_id,
    _text,
    scene,
)

#: The follow-up the task drafts (plain words; no client's name).
DRAFT = (
    "Hi Sam,\n"
    "As we decided on Tuesday, the launch moves to Friday 12 June and the printing goes to the "
    "second supplier.\n"
    "Best,\nAlex"
)
DECIDED = "the launch moves to Friday 12 June"
ANSWER = "Wrote the follow-up draft to follow-up.md."
ASK = "ask what we decided for Hartley's and draft the follow-up"


@pytest.fixture(autouse=True)
def _not_scratch(monkeypatch):
    """The test's folders live under the PC's temporary folder, which the
    work record reads as scratch for another app's chat: not here."""
    monkeypatch.setattr(outside, "SCRATCH_MARKERS", ())


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _on(scene, monkeypatch) -> None:
    _door(scene)
    assert _switch(scene, CLAUDE, True).status_code == 200
    # Saving a file runs unasked here (the card is 44-a's test).
    monkeypatch.setitem(scene.platform.permissions._base, "write_file", "allow")


def _drafting(scene, folder, *, text: str = DRAFT, name: str = "follow-up.md", answer: str = ANSWER,
              before_check=None, words: str = ASK) -> tuple[str, str]:
    """One task from Claude desktop that writes ``name`` in ``folder``; the
    app waits for its end. ``before_check(path)`` runs between the run's end
    and the check that answers the app."""
    _script(scene, [
        [ToolCall(id="c1", name="write_file", arguments={"path": name, "content": text})],
        answer,
    ])

    async def go():
        async with McpApp(scene, _key(scene, CLAUDE)) as app:
            tid = _task_id(await app.call("jarvis_task_start", {"words": words, "folder": str(folder)}))
            for _ in range(60):
                got = await app.call("jarvis_task_check", {"id": tid, "wait_s": 1})
                if "still working" not in _text(got) and "waiting" not in _text(got):
                    break
            if before_check is not None:
                before_check(folder / name)
                got = await app.call("jarvis_task_check", {"id": tid, "wait_s": 0})
            return tid, _text(got)

    return asyncio.run(go())


def _hartleys_client(tmp_path, monkeypatch):
    """Hartleys is a confirmed client whose folder is ``Clients/Hartleys``."""
    clients = tmp_path / "Clients" / "Hartleys"
    clients.mkdir(parents=True)
    monkeypatch.setattr(store, "load_map", lambda engine: make_map(confirmed=[(H_ID, "Hartleys", [str(clients)])]))
    return clients


def _plain(tmp_path, name: str = "Launch"):
    folder = tmp_path / "Projects" / name
    folder.mkdir(parents=True)
    return folder


def _record_chat(scene, args: dict, app: str = CLAUDE) -> str:
    r = Door(scene, _key(scene, app)).call("chat_record", args)
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False, result
    return result["content"][0]["text"]


def _entries(scene, folder) -> dict[str, dict]:
    work_map(scene.engine, scene.platform.config.home).refresh(force=True)
    r = scene.client.get("/work-record/entries", params={"folder": str(folder)})
    assert r.status_code == 200, r.text
    return {e["id"]: e for e in r.json()["entries"]}


def _seed_run(scene, folder, *, origin: str, task: str = "draft the note") -> str:
    with session_scope(scene.engine) as db:
        s = Session(task=task, origin=origin, status=SessionStatus.COMPLETED, workspace_path=str(folder),
                    summary="Drafted it.")
        db.add(s)
        db.commit()
        return s.id


# --------------------------------------------------------------------------- #
# D-44.1 through 44-a's wall: the draft's text goes back, or the link only
# --------------------------------------------------------------------------- #
def test_a_plain_folder_gives_the_drafts_text_back(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    folder = _plain(tmp_path, "Hartleys follow-up")
    tid, text = _drafting(scene, folder)
    draft = folder / "follow-up.md"
    assert draft.read_text(encoding="utf-8") == DRAFT, "the draft is a document in Iron Jarvis's folder"
    assert text.startswith(f"Task {tid}: Done.")
    assert app_work.DRAFT_HEAD.format(path=str(draft)) in text
    assert DECIDED in text and "Best,\nAlex" in text, "the draft's own text, whole"
    # Inside the one fence, after the files it made, as data.
    fenced = text.split(app_work.FROM_TASK, 1)[1]
    assert fenced.index(str(draft)) < fenced.index(DECIDED)
    assert app_work.run_link(tid) in text


def test_a_clients_folder_gives_the_link_only(scene, tmp_path, monkeypatch):
    clients = _hartleys_client(tmp_path, monkeypatch)
    _on(scene, monkeypatch)
    tid, text = _drafting(scene, clients)
    assert (clients / "follow-up.md").read_text(encoding="utf-8") == DRAFT, "the draft stays in Iron Jarvis"
    assert text == app_work.HELD_CLIENT.format(words="Done", link=app_work.run_link(tid))
    assert DECIDED not in text


def test_the_drafts_text_is_read_by_the_same_wall(scene, tmp_path, monkeypatch):
    """The draft's text is judged as it is sent: the run wrote plain words,
    then the file came to name a client (the owner, or another program,
    changed it before the app asked). Nothing the run did or was told names
    the client: only the wall reading the draft's text keeps it."""
    _hartleys_client(tmp_path, monkeypatch)
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)

    def names_the_client(path):
        path.write_text(DRAFT + "\nCopy to Hartleys.", encoding="utf-8")

    tid, text = _drafting(scene, folder, before_check=names_the_client, words="draft the follow-up")
    assert text == app_work.HELD_CLIENT.format(words="Done", link=app_work.run_link(tid))
    assert DECIDED not in text


def test_forcing_the_wall_open_sends_the_clients_draft_back(scene, tmp_path, monkeypatch):
    """The link-only answer is the WALL's decision, never a second rule."""
    clients = _hartleys_client(tmp_path, monkeypatch)
    _on(scene, monkeypatch)
    monkeypatch.setattr(wall, "may_tell", lambda *a, **k: True)
    _tid, text = _drafting(scene, clients)
    assert DECIDED in text


def test_a_draft_reached_through_a_link_is_judged_where_it_really_is(scene, tmp_path, monkeypatch):
    """A draft whose folder is a link into a client's folder (its text and
    its path name no client) is asked about where it really is."""
    import os

    ac = tmp_path / "Work" / "AC-001"
    ac.mkdir(parents=True)
    (ac / "letter.md").write_text("Plain words, no names.", encoding="utf-8")
    monkeypatch.setattr(store, "load_map", lambda engine: make_map(confirmed=[(H_ID, "Hartleys", [str(ac)])]))
    plain = _plain(tmp_path)
    link = plain / "shared"
    try:
        os.symlink(ac, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        import subprocess

        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(ac)], capture_output=True)
        if made.returncode != 0:
            pytest.skip("this PC cannot make a folder link")
    row = SimpleNamespace(id="session_x", task="draft it", origin="app:" + CLAUDE)
    through = str(link / "letter.md")
    found = app_work.drafts([through])
    assert [d.text for d in found] == ["Plain words, no names."]
    assert os.path.normcase(found[0].real) == os.path.normcase(os.path.realpath(ac / "letter.md"))
    # H-37: the wall resolves every path it is asked about, so the path as
    # named is judged where it really is too (it was the control before).
    assert app_work.held_back(scene.platform, row, "", [through], texts=[found[0].text]) == "client"
    plain_draft = plain / "mine.md"
    plain_draft.write_text("Plain words, no names.", encoding="utf-8")
    assert app_work.held_back(scene.platform, row, "", [str(plain_draft)], texts=[found[0].text]) == "", (
        "the control: a draft in the plain folder passes")
    assert app_work.held_back(scene.platform, row, "", app_work._for_the_wall([through], found),
                              texts=[found[0].text]) == "client"


def test_only_text_documents_are_read_each_cut_and_at_most_three(tmp_path):
    long = tmp_path / "long.md"
    long.write_text("word " * 3000, encoding="utf-8")
    sheet = tmp_path / "numbers.xlsx"
    sheet.write_bytes(b"PK\x03\x04 not read")
    big = tmp_path / "big.txt"
    big.write_text("x" * (app_work.DRAFT_BYTES + 1), encoding="utf-8")
    notes = [tmp_path / f"n{i}.txt" for i in range(4)]
    for i, n in enumerate(notes):
        n.write_text(f"note {i}", encoding="utf-8")
    found = app_work.drafts([str(sheet), str(big), str(long), "relative.md", str(tmp_path / "gone.md"),
                             *map(str, notes)])
    assert [d.path for d in found] == [str(long), str(notes[0]), str(notes[1])]
    assert found[0].text == ("word " * 3000)[: app_work.DRAFT_CHARS].rstrip() + app_work.DRAFT_CUT
    assert found[1].text == "note 0"


def test_a_word_document_and_an_email_are_read_as_drafts(tmp_path):
    from docx import Document

    doc = Document()
    doc.add_paragraph("Hi Sam, the launch moves to Friday.")
    word = tmp_path / "follow-up.docx"
    doc.save(str(word))
    mail = tmp_path / "follow-up.eml"
    mail.write_text("Subject: Launch\n\nThe printing goes to the second supplier.", encoding="utf-8")
    found = {d.path: d.text for d in app_work.drafts([str(word), str(mail)])}
    assert "the launch moves to Friday" in found[str(word)]
    assert "the second supplier" in found[str(mail)]


def test_two_reports_of_one_chat_at_once_make_one_row_with_both_tasks(scene, tmp_path, monkeypatch):
    """A report reads its row, checks its tasks and writes the row back under
    one lock: a second report of the same chat waits for the first, so it
    never makes a second row or loses the first one's task."""
    import threading

    folder = _plain(tmp_path)
    first = _seed_run(scene, folder, origin="app:" + CLAUDE)
    second = _seed_run(scene, folder, origin="app:" + CLAUDE)
    real = reported.handed_by
    second_done = threading.Event()

    def slow(db, app, ids):
        if ids == [first]:
            second_done.wait(timeout=2)  # the second report runs now if nothing holds it
        return real(db, app, ids)

    monkeypatch.setattr(reported, "handed_by", slow)
    args = {"title": "The note", "chat_id": "c1"}
    a = threading.Thread(target=reported.record, args=(scene.engine, CLAUDE, {**args, "tasks": [first]}))
    a.start()

    def run_second():
        try:
            reported.record(scene.engine, CLAUDE, {**args, "tasks": [second]})
        finally:
            second_done.set()

    b = threading.Thread(target=run_second)
    b.start()
    a.join(10)
    b.join(10)
    rows = reported.rows(scene.engine, CLAUDE)
    assert len(rows) == 1 and rows[0]["reports"] == 2
    assert sorted(rows[0]["tasks"]) == sorted([first, second])


def test_a_secret_in_a_draft_is_masked_before_it_goes_back(tmp_path):
    draft = tmp_path / "note.txt"
    draft.write_text("Log in with password=not-a-real-one for now.", encoding="utf-8")
    [found] = app_work.drafts([str(draft)])
    assert "not-a-real-one" not in found.text and "password=***" in found.text


# --------------------------------------------------------------------------- #
# a workflow run another app started: the same draft, the same wall (44-b)
# --------------------------------------------------------------------------- #
def _workflow_record(scene, draft) -> WorkflowRunRecord:
    from iron_jarvis.workflows.engine import WorkflowEngine

    WorkflowStore(scene.engine).save("Weekly note", [{"name": "write", "task": "Write the weekly note."}])
    wf = WorkflowStore(scene.engine).load_def("Weekly note")
    rec = WorkflowEngine(scene.platform, scene.platform.orchestrator).create_record(wf, started_by="app:" + CLAUDE)
    with session_scope(scene.engine) as db:
        row = db.get(WorkflowRunRecord, rec.id)
        row.status = "completed"
        row.outputs_json = json.dumps({"write": {"status": "completed", "summary": "Wrote the note.",
                                                 "created_paths": [str(draft)]}})
        db.add(row)
        db.commit()
        db.refresh(row)
        db.expunge(row)
    return row


def test_a_workflow_runs_draft_goes_back_through_the_same_wall(scene, tmp_path, monkeypatch):
    _hartleys_client(tmp_path, monkeypatch)
    folder = _plain(tmp_path)
    draft = folder / "weekly.md"
    draft.write_text(DRAFT, encoding="utf-8")
    rec = _workflow_record(scene, draft)
    got = app_work.workflow_answer_for(scene.platform, rec)
    assert got["held"] == ""
    assert app_work.DRAFT_HEAD.format(path=str(draft)) in got["words"] and DECIDED in got["words"]
    draft.write_text(DRAFT + "\nCopy to Hartleys.", encoding="utf-8")
    got = app_work.workflow_answer_for(scene.platform, rec)
    assert got["words"] == app_work.HELD_CLIENT.format(words="Done", link=app_work.WORKFLOWS_LINK)


# --------------------------------------------------------------------------- #
# both records point at each other
# --------------------------------------------------------------------------- #
def test_both_work_record_rows_link_to_each_other(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    folder = _plain(tmp_path, "Hartleys follow-up")
    tid, _text_back = _drafting(scene, folder)
    said = _record_chat(scene, {"title": "Hartley's follow-up", "summary": "Jarvis drafted the follow-up.",
                                "folders": [str(folder)], "tasks": [tid]})
    assert reported.LINKED.format(what="task", ids=tid) in said
    [rep] = reported.rows(scene.engine, CLAUDE)
    assert rep["tasks"] == [tid]
    chat_id = f"outside:claude-chat:r:{rep['id']}"
    run_id = f"run:{tid}"
    shown = _entries(scene, folder)
    assert set(shown) == {chat_id, run_id}, "both are work under that folder"
    run, chat = shown[run_id], shown[chat_id]
    assert run["origin"] == "app:" + CLAUDE
    assert [f["path"] for f in run["files"]] == [str(folder / "follow-up.md")], "the draft is on the run's row"
    assert run["linked"] == [{"how": "asked_in", "app": CLAUDE, "title": "Hartley's follow-up",
                              "href": "/memory?work=" + chat_id.replace(":", "%3A")}]
    assert chat["linked"] == [{"how": "handed", "app": CLAUDE, "title": run["title"],
                               "href": f"/sessions/{tid}"}]
    assert run["title"] == ASK
    # The piece of work opened on its own says the same, both ways.
    for wanted, other in ((run_id, chat), (chat_id, run)):
        r = scene.client.get("/work-record/piece", params={"id": wanted})
        assert r.status_code == 200, r.text
        assert r.json()["entry"]["linked"] == shown[wanted]["linked"], wanted
    # What a chat in Iron Jarvis is told says which app asked.
    assert "agent run · from Claude desktop" in B.work_block(scene.platform, folder=str(folder))


def test_a_chat_links_only_tasks_its_own_app_handed(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    mine = _seed_run(scene, folder, origin="app:" + CLAUDE)
    codex = _seed_run(scene, folder, origin="app:codex")
    owners = _seed_run(scene, folder, origin="chat")
    said = _record_chat(scene, {"title": "The note", "folders": [str(folder)],
                                "tasks": [mine, codex, owners, "session_nope", 7, mine]})
    assert reported.LINKED.format(what="task", ids=mine) in said
    assert reported.NOT_LINKED.format(ids=f"{codex}, {owners}, session_nope", which="each is",
                                      label="Claude desktop") in said
    with session_scope(scene.engine) as db:
        [row] = db.exec(select(ReportedChat)).all()
        assert json.loads(row.tasks_json) == [mine]
    shown = _entries(scene, folder)
    assert shown[f"run:{codex}"]["linked"] == [] and shown[f"run:{owners}"]["linked"] == []
    assert [x["title"] for x in shown[f"run:{mine}"]["linked"]] == ["The note"]


def test_a_link_is_checked_again_when_it_is_shown(scene, tmp_path, monkeypatch):
    """A row written some other way (an old Undo, a hand-edited database)
    never links a run of another app, and a run that is gone is not shown."""
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    mine = _seed_run(scene, folder, origin="app:" + CLAUDE)
    codex = _seed_run(scene, folder, origin="app:codex")
    got = reported.record(scene.engine, CLAUDE, {"title": "The note", "folders": [str(folder)], "tasks": [mine]})
    with session_scope(scene.engine) as db:
        row = db.get(ReportedChat, got["id"])
        row.tasks_json = json.dumps([mine, codex, "session_gone"])
        db.add(row)
        db.commit()
    shown = _entries(scene, folder)
    assert [x["href"] for x in shown[f"outside:claude-chat:r:{got['id']}"]["linked"]] == [f"/sessions/{mine}"]
    assert shown[f"run:{codex}"]["linked"] == []
    with session_scope(scene.engine) as db:
        db.delete(db.get(Session, mine))
        db.commit()
    assert _entries(scene, folder)[f"outside:claude-chat:r:{got['id']}"]["linked"] == []


def test_a_repeat_report_adds_its_tasks_and_undo_puts_back_what_it_replaced(scene, tmp_path, monkeypatch):
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap.connector_tools import ChatRecordTool

    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    first = _seed_run(scene, folder, origin="app:" + CLAUDE)
    second = _seed_run(scene, folder, origin="app:" + CLAUDE)
    ctx = ToolContext(workspace=tmp_path, session_id="mcp:app:" + CLAUDE, agent_run_id="",
                      config=scene.platform.config, event_bus=scene.platform.event_bus, engine=scene.engine)
    tool = ChatRecordTool(scene.platform)
    asyncio.run(tool.execute({"title": "The note", "chat_id": "c1", "tasks": [first]}, ctx))
    args = {"title": "The note", "chat_id": "c1", "tasks": [second]}
    undo = asyncio.run(tool.capture_undo(args, ctx))
    asyncio.run(tool.execute(args, ctx))
    assert reported.rows(scene.engine)[0]["tasks"] == [first, second]
    asyncio.run(tool.execute({"title": "The note", "chat_id": "c1"}, ctx))
    assert reported.rows(scene.engine)[0]["tasks"] == [first, second], "a report naming none keeps them"
    asyncio.run(tool.revert(undo, ctx))
    assert reported.rows(scene.engine)[0]["tasks"] == [first]


def test_a_chat_names_at_most_its_newest_tasks():
    many = [f"s{i}" for i in range(reported.TASKS_MAX + 5)]
    assert reported.task_ids(many) == many[: reported.TASKS_MAX]
    assert reported.merged_tasks(many[:reported.TASKS_MAX], ["new"]) == [*many[1:reported.TASKS_MAX], "new"]
    assert reported.task_list(None) == [] and reported.task_list("not json") == []


def test_an_undo_kept_before_the_tasks_existed_puts_none_back(scene, tmp_path):
    got = reported.record(scene.engine, CLAUDE, {"title": "The note", "chat_id": "c1"})
    before = reported.snapshot(scene.engine, CLAUDE, "id:c1")
    before.pop("tasks_json")
    reported.restore(scene.engine, CLAUDE, "id:c1", before)
    with session_scope(scene.engine) as db:
        assert db.get(ReportedChat, got["id"]).tasks_json == "[]"


def test_a_codex_chats_report_links_its_task_both_ways(scene, tmp_path, monkeypatch):
    """Codex's (and Claude Code's) report only adds to the chat read from its
    own files: the link reaches THAT chat's row through its report."""
    import tempfile

    monkeypatch.setattr(outside, "READS_DISK", True)
    pc_temp = tmp_path / "pc-temp"
    pc_temp.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(pc_temp))
    folder = _plain(tmp_path)
    x1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    home = tmp_path / "codex-home" / "sessions" / "2026" / "11" / "11"
    home.mkdir(parents=True)
    lines = [
        {"timestamp": "2026-11-11T09:00:00.000Z", "type": "session_meta",
         "payload": {"id": x1, "cwd": str(folder), "originator": "Codex Desktop", "source": "vscode"}},
        {"timestamp": "2026-11-11T09:00:00.000Z", "type": "response_item",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Plan the launch"}]}},
        {"timestamp": "2026-11-11T09:20:00.000Z", "type": "response_item",
         "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done"}]}},
    ]
    (home / f"rollout-2026-11-11T09-00-00-{x1}.jsonl").write_text(
        "\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    outside.forget_cache()
    task = _seed_run(scene, folder, origin="app:codex", task="draft the launch note")
    got = reported.record(scene.engine, "codex", {"title": "Launch plan", "folders": [str(folder)],
                                                  "summary": "Jarvis drafted the note.", "tasks": [task]},
                          now=datetime(2026, 11, 11, 9, 25))
    assert got["linked"] == [task]
    shown = _entries(scene, folder)
    chat_id = f"outside:codex:{x1}"
    assert shown[chat_id]["linked"] == [{"how": "handed", "app": "codex", "title": "draft the launch note",
                                         "href": f"/sessions/{task}"}]
    assert shown[f"run:{task}"]["linked"] == [{"how": "asked_in", "app": "codex", "title": "Launch plan",
                                               "href": "/memory?work=" + chat_id.replace(":", "%3A")}]


def test_a_chat_kept_out_of_the_work_record_is_not_named_on_the_run(scene, tmp_path, monkeypatch):
    _on(scene, monkeypatch)
    folder = _plain(tmp_path)
    task = _seed_run(scene, folder, origin="app:" + CLAUDE)
    reported.record(scene.engine, CLAUDE, {"title": "The note", "folders": [str(folder)], "tasks": [task]})
    assert _entries(scene, folder)[f"run:{task}"]["linked"], "the control"
    scene.platform.config.other_tools_in_memory = "codex"
    assert _entries(scene, folder)[f"run:{task}"]["linked"] == []


def test_a_clients_page_shows_both_links(scene, tmp_path, monkeypatch):
    folder = _plain(tmp_path, "Hartleys")
    made = scene.client.post("/clients", json={"folder": str(folder)})
    assert made.status_code == 200, made.text
    client_id = made.json()["client"]["id"]
    task = _seed_run(scene, folder, origin="app:" + CLAUDE)
    got = reported.record(scene.engine, CLAUDE, {"title": "The note", "folders": [str(folder)], "tasks": [task]})
    work_map(scene.engine, scene.platform.config.home).refresh(force=True)
    page = scene.client.get(f"/clients/{client_id}")
    assert page.status_code == 200, page.text
    linked = {e["id"]: e["linked"] for e in page.json()["entries"]}
    assert [x["href"] for x in linked[f"run:{task}"]] == [
        "/memory?work=" + f"outside:claude-chat:r:{got['id']}".replace(":", "%3A")]
    assert [x["href"] for x in linked[f"outside:claude-chat:r:{got['id']}"]] == [f"/sessions/{task}"]


def test_links_that_cannot_be_read_leave_the_rows_as_they_were(scene, tmp_path, monkeypatch):
    from iron_jarvis.workmap import app_links

    folder = _plain(tmp_path)
    task = _seed_run(scene, folder, origin="app:" + CLAUDE)
    reported.record(scene.engine, CLAUDE, {"title": "The note", "folders": [str(folder)], "tasks": [task]})

    def boom(*a, **k):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(app_links, "links_for", boom)
    shown = _entries(scene, folder)
    assert shown[f"run:{task}"]["linked"] == [] and len(shown) == 2


# --------------------------------------------------------------------------- #
# the app is told how to link them, without the owner doing anything
# --------------------------------------------------------------------------- #
def test_the_app_is_told_to_name_its_tasks_when_it_records_the_chat(scene):
    from iron_jarvis.mcpserver.server import MCP_APP_LINE
    from iron_jarvis.workmap.connector_tools import ChatRecordTool

    started = app_work.STARTED.format(id="session_1", title="t")
    assert "chat_record" in started and "session_1 under tasks" in started
    assert "chat_record" in MCP_APP_LINE and "under tasks" in MCP_APP_LINE
    tool = ChatRecordTool(scene.platform)
    assert "tasks" in tool.input_schema["properties"] and "jarvis_task_start" in tool.description
