"""H-1 (north star 3, everything can be reviewed): A CHANGE TO A FILE IS
RECORDED AS ONE.

The security ledger (``detections/ledger``) decides from ``FILE_WRITE_TOOLS``
which tool calls are recorded as ``file.write``. ``word_live_edit`` (32-a,
the document open in Word) and ``restore_document_version`` (34-a, a version
put back over a file) were not in it, so their writes were recorded as
``tool.called`` and the record of file changes did not show them. Each is now
a ``file.write`` with the ABSOLUTE path it really wrote (``Tool.wrote_path``,
kept on the call's row as ``ToolInvocation.wrote``): the call may name the
document by a bare file name, a path relative to the chat's folder, or not at
all ("the one in front").

And the test that catches the next one: every registered tool that says, in
any of the app's own words, that it writes a file (the rehearsal's reading of
what a call would do, the arguments a tool declares it writes, the task's
write rules, the honesty notes' list of file changers) or in its own code (it
reports files it made, or keeps a file's Undo; or its class is a writer's)
is recorded as a file.write, is a command (recorded as
``command.executed``), or is named below with its one reason.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.deliverables.scope import WRITE_ARGS
from iron_jarvis.detections import ledger as L
from iron_jarvis.documents import office_live as O
from iron_jarvis.tools import rehearsal as R
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

#: Reviewed: a tool that writes a file and is NOT recorded as a file.write,
#: each with its one reason. Every entry must still be a tool the walk sees.
EXEMPT = {
    "apply_changes": "each change in the batch is made through its own tool's call, and that call's row is "
                     "recorded as its own file change",
    "batch_documents": "a batch READER: its row is recorded as file.read of what it reads (the read rules "
                       "need it); the results go to a new folder it names in its answer",
    "browser_click": "acts on a web page; a file the page saves is the page's, the call names none",
    "browser_fill_form": "acts on a web page; a file the page saves is the page's, the call names none",
    "browser_press_key": "acts on a web page; a file the page saves is the page's, the call names none",
    "browser_type": "acts on a web page; a file the page saves is the page's, the call names none",
    "web_action": "acts on a web page; a file the page saves is the page's, the call names none",
    # Next leaps 35-b: the four acting tools. A Save box's path is checked by
    # code before it is typed (desktop/acting.check_save_path) and the file is
    # counted by the reply's folder comparison (folder_changes.UNJOURNALED_TOOLS).
    "desktop_press": "acts in another program's window; a file that program saves is the program's, and the "
                     "reply's folder comparison counts it",
    "desktop_type": "acts in another program's window; a file that program saves is the program's, and the "
                    "reply's folder comparison counts it",
    "desktop_choose": "acts in another program's window; a file that program saves is the program's, and the "
                      "reply's folder comparison counts it",
    "desktop_key": "acts in another program's window; a file that program saves is the program's, and the "
                   "reply's folder comparison counts it",
    "create_agent": "writes Iron Jarvis's own instructions file for the agent, at a place the call does "
                    "not name",
    "notebook": "writes the run's own NOTES.md, at a place the call does not name",
    "skill_create": "writes Iron Jarvis's own SKILL.md for the skill, at a place the call does not name",
    "skill_update": "writes Iron Jarvis's own SKILL.md for the skill, at a place the call does not name",
    "ltm_append": "adds to a memory base Iron Jarvis keeps, at a place the call does not name",
    "generate_media": "makes a NEW file whose name and folder it picks (its created_paths, kept for Undo); "
                      "it changes no file a call names",
    "pixio_generate": "makes a NEW file whose name and folder it picks (its created_paths, kept for Undo); "
                      "it changes no file a call names",
    "pixio_status": "saves a finished job's NEW file under a name it picks (its created_paths); it changes "
                    "no file a call names",
    # H-1 review: found by the code signals below.
    "stack_apply": "makes NEW PDFs in the chat's folder from the plan the user confirmed on its card (its "
                   "created_paths, kept for Undo); it changes no file, the scan included",
    "transcribe_recording": "saves the transcript and notes as NEW files in the chat's folder under names it "
                            "picks (its created_paths, kept for Undo); it changes no file a call names",
    "browser_screenshot": "saves the picture as a NEW file under a name it picks (its created_paths); it "
                          "changes no file a call names",
    "delegate_remote": "saves the files another computer sent back as NEW files in the chat's folder, under "
                       "the names it sent (checked here; its created_paths); it changes no file a call names. "
                       "NOT BUILT: a new file a tool names itself is not yet listed as a file change",
    "brain_save": "adds a note to the person's memory base, as ltm_append (its family) does, at a place the "
                  "call does not name",
}

#: H-1 review: what in a tool's OWN code says it writes a file: it reports
#: files it made (``created_paths``) or keeps a file's Undo (a file descriptor,
#: a files delete), in the ``execute`` or ``capture_undo`` its class defines.
_CODE_SIGNALS = ("created_paths=", "files_delete", "make_file_descriptor", "capture_file_inverse")


@pytest.fixture(scope="module")
def registry(tmp_path_factory):
    app = create_app(str(tmp_path_factory.mktemp("h1walk") / "home"))
    return app.state.platform.registry


def _says_it_writes_a_file(name: str, tool: object) -> list[str]:
    """Every one of the app's own statements that ``name`` writes a file."""
    why: list[str] = []
    try:
        if R.effect_of(name, {}, tool).noun == "file":
            why.append("the rehearsal reads its call as a file change")
    except Exception:  # noqa: BLE001 — a tool's own describe_effect that needs real args
        pass
    if getattr(tool, "workspace_paths", ()):
        why.append("it declares the arguments that name a file it writes")
    if name in WRITE_ARGS:
        why.append("the task's write rules list what it writes")
    if name in CT._FILE_CHANGING_TOOLS or name in CT._CHANGES_A_FILE_UNNAMED:
        why.append("the honesty notes count it as changing a file")
    own = ""
    for method in ("execute", "capture_undo"):
        fn = vars(type(tool)).get(method)
        try:
            own += inspect.getsource(fn) if fn is not None else ""
        except (OSError, TypeError):  # no source to read (a built tool)
            pass
    if any(signal in own for signal in _CODE_SIGNALS):
        why.append("its own code reports a file it made or keeps a file's Undo")
    return why


def _writers(registry) -> dict[str, list[str]]:
    """Every registered tool the app says writes a file, and (H-1 review) a
    tool of the same kind as one of them (its class is a writer's class)."""
    writers = {n: why for n in sorted(registry.names()) if (why := _says_it_writes_a_file(n, registry.get(n)))}
    kinds = {type(registry.get(n)): n for n in writers}
    for n in sorted(registry.names()):
        if n not in writers:
            family = [kinds[c] for c in type(registry.get(n)).__mro__[1:] if c in kinds]
            if family:
                writers[n] = [f"it is a kind of {family[0]}"]
    return writers


def test_every_registered_tool_that_writes_a_file_is_recorded_as_one_or_named_with_its_reason(registry):
    """MUTATION (red): take ``word_live_edit`` or ``restore_document_version``
    out of ``FILE_WRITE_TOOLS``; drop the code signals (``stack_apply`` and
    ``transcribe_recording`` are then exemptions for tools the walk does not
    see) or the family signal (``brain_save`` the same)."""
    writers = _writers(registry)
    missing = {n: why for n, why in writers.items()
               if n not in L.FILE_WRITE_TOOLS and n not in L.COMMAND_TOOLS and n not in EXEMPT}
    assert missing == {}, f"tools that write a file and are not recorded as a file change: {missing}"
    # The walk sees what it is about (it is not reading nothing).
    for name in ("word_live_edit", "slides_live_edit", "restore_document_version", "write_file", "excel_live_edit"):
        assert name in writers and name in L.FILE_WRITE_TOOLS, name
    stale = sorted(n for n in EXEMPT if registry.get(n) is not None and n not in writers)
    assert stale == [], f"an exemption for a tool that no longer says it writes a file: {stale}"
    assert len(set(EXEMPT) & set(writers)) >= 10, "the walk sees the exempt writers (it is not reading nothing)"
    assert not set(EXEMPT) & set(L.FILE_WRITE_TOOLS), "a tool is either recorded or exempt, never both"
    unregistered = sorted(set(L.FILE_WRITE_TOOLS) - set(registry.names()))
    assert unregistered == [], f"FILE_WRITE_TOOLS names a tool nobody registers: {unregistered}"


# --------------------------------------------------------------------------- #
# the two that were missing, through the real registry and the real ledger
# --------------------------------------------------------------------------- #


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    ws = tmp_path / "work"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, session_id="session_h1f", agent_run_id="run_h1f", config=p.config,
                      event_bus=p.event_bus, engine=p.engine, turn_id="turn-h1f")
    return p, ctx, ws


def _invoke(p, ctx, tool: str, args: dict):
    return asyncio.run(p.registry.invoke(tool, args, ctx, p.permissions, session_allow=[tool]))


def _events(p, tool: str) -> list[dict]:
    return [e for e in L.events_for_session(p.engine, "session_h1f") if e["tool"] == tool]


def test_a_version_put_back_is_recorded_as_a_change_to_the_file_by_its_absolute_path(desk):
    """The call names the document relative to the chat's folder; the record
    names the file it really wrote. MUTATION (red): ``wrote_path`` returns ""
    -> the record says the bare name."""
    from tests.test_leap34a_versions import SPLIT, report

    p, ctx, ws = desk
    doc = report(ws / "report.docx")
    changed = _invoke(p, ctx, "docx_edit", {
        "path": str(doc), "scope_blocks": ["t:1"],
        "operations": [{"op": "replace_block", "block": "t:1", "markdown": SPLIT}],
    })
    assert changed.ok, changed.error
    res = _invoke(p, ctx, "restore_document_version", {"path": "report.docx", "version": 1})
    assert res.ok, res.error
    (event,) = _events(p, "restore_document_version")
    assert event["action"] == "file.write"
    assert event["path"] == str(doc.resolve()) and Path(event["path"]).is_absolute(), event
    with session_scope(p.engine) as db:
        row = db.exec(select(ToolInvocation).where(ToolInvocation.tool == "restore_document_version")).one()
    assert json.loads(row.args_json)["path"] == "report.docx", "the call's own arguments are kept as they were"


class _Word:
    """A stand-in for the Word child (GitHub's runners have no Word): it
    answers the plan and the change with the document's FULL path."""

    def __init__(self, path: str) -> None:
        self.path = path

    def __call__(self, request: dict, timeout: float) -> dict:
        if request["op"] == "look":  # H-23: a change lands only on the document a look read
            return {"ok": True, "word_open": True, "protected_view": [],
                    "documents": [{"name": "Letter.docx", "path": self.path, "active": True}],
                    "selection": {"document": "Letter.docx", "path": self.path, "start": 17, "end": 50, "text": "a"}}
        base = {"ok": True, "document": "Letter.docx", "path": self.path, "paragraphs": 1, "track_changes": False,
                "steps": [{"n": 1, "op": "replace_range", "summary": "characters 17-50"}]}
        if request["op"] == "apply":
            if request.get("undo_path"):
                Path(request["undo_path"]).write_text(json.dumps({"head": {"document": "Letter.docx"}}) + "\n",
                                                      encoding="utf-8")
            return {**base, "saved": False, "word_undo": True,
                    "changes": [{"where": "characters 17-50", "before": "a", "after": "b"}]}
        return base


EDIT_IN_FRONT = {"ops": [{"op": "replace_range", "start": 17, "end": 50, "expect": "a", "text": "b"}]}


def test_a_change_to_the_document_open_in_word_is_recorded_as_a_change_to_that_file(desk, monkeypatch):
    """"The one in front": the call names no document at all. MUTATION (red):
    take ``word_live_edit`` out of ``FILE_WRITE_TOOLS`` -> ``tool.called``;
    drop ``wrote=`` in the registry -> no path."""
    p, ctx, ws = desk
    full = str((ws / "Letters" / "Letter.docx").resolve())
    monkeypatch.setattr(O, "_ask_worker", _Word(full))
    monkeypatch.setattr(O, "_read_refusal", lambda path: "")
    assert _invoke(p, ctx, "word_live_look", {}).ok
    res = _invoke(p, ctx, "word_live_edit", json.loads(json.dumps(EDIT_IN_FRONT)))
    assert res.ok, res.error
    (event,) = _events(p, "word_live_edit")
    assert event["action"] == "file.write" and event["path"] == full, event
    # A document Word has not saved anywhere yet has no file: the record
    # says the name the call gave, never a made-up path.
    monkeypatch.setattr(O, "_ask_worker", _Word(""))
    ctx.thread_id = "another chat"  # its own look: one there named Letter.docx, not two
    assert _invoke(p, ctx, "word_live_look", {}).ok
    res = _invoke(p, ctx, "word_live_edit", {"document": "Letter.docx", **json.loads(json.dumps(EDIT_IN_FRONT))})
    assert res.ok, res.error
    later = _events(p, "word_live_edit")[-1]
    assert later["action"] == "file.write" and later["path"] == "Letter.docx", later


def test_a_failed_call_never_names_a_file_it_did_not_write():
    """``wrote`` is kept only for a call that succeeded, as its tool says it,
    and only as an absolute path (``registry._wrote_of``)."""
    from types import SimpleNamespace

    from iron_jarvis.tools.base import ToolResult
    from iron_jarvis.tools.registry import _wrote_of

    tool = SimpleNamespace(name="t", wrote_path=lambda args, result: (result.data or {}).get("path"))
    here = str(Path.cwd().resolve() / "a.docx")
    assert _wrote_of(tool, {}, ToolResult(ok=True, data={"path": here})) == here
    assert _wrote_of(tool, {}, ToolResult(ok=False, error="x", data={"path": here})) == ""
    assert _wrote_of(tool, {}, ToolResult(ok=True, data={"path": "a.docx"})) == ""
    boom = SimpleNamespace(name="t", wrote_path=lambda args, result: 1 / 0)
    assert _wrote_of(boom, {}, ToolResult(ok=True)) == ""


def test_matching_two_lists_is_a_file_change_only_when_it_saved_one(desk):
    """Through the real registry and the real ledger (H-1 review: a row built
    by hand proved nothing). MUTATION (red): ``ExcelReconcileTool.wrote_path``
    returns "" -> the saved workbook is recorded as a plain call."""
    from tests.test_excel_reconcile_v1469 import BANK, GL, _books

    p, ctx, ws = desk
    _books(ws)
    plain = _invoke(p, ctx, "excel_reconcile", {"a": dict(BANK), "b": dict(GL)})
    assert plain.ok, plain.error
    saved = _invoke(p, ctx, "excel_reconcile", {"a": dict(BANK), "b": dict(GL), "save_as": "out/October rec"})
    assert saved.ok, saved.error
    target = (ws / "out" / "October rec.xlsx").resolve()
    assert target.is_file()
    first, second = _events(p, "excel_reconcile")
    assert first["action"] == "tool.called" and "path" not in first, first
    assert second["action"] == "file.write" and second["path"] == str(target), second


def test_a_download_renamed_is_recorded_as_a_change_to_the_file_by_its_absolute_path(desk, tmp_path):
    """The call names the download by its id and the new name alone. MUTATION
    (red): ``DownloadManageTool.wrote_path`` returns "" -> no path."""
    from tests.test_browser_downloads_v14430 import _download

    p, ctx, _ws = desk
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    entry, original = _download(p.registry.get("download_manage").ledger, downloads)
    res = _invoke(p, ctx, "download_manage", {"download": entry["id"], "action": "rename", "to": "Oct 2026.pdf"})
    assert res.ok, res.error
    assert not original.exists()
    (event,) = _events(p, "download_manage")
    renamed = downloads / "Oct 2026.pdf"
    assert event["action"] == "file.write" and event["path"] == str(renamed) and renamed.is_file(), event
