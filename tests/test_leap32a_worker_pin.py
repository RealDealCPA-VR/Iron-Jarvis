"""The live-Office child's pins (idea 32, phase 32-a).

* Only the two COM workers import the Windows bridge, and only inside their
  functions: a call into Word or Excel can wait forever, and it must never run
  in the daemon.
* The Office child never STARTS an Office program, never opens, saves or
  closes a document, and never switches Track Changes (D-32.1). Read from its
  code, so a later edit cannot slip one in.
* The frozen app can start it (the fast path and the hidden subcommand stay
  identical), it is a child through ``core/procs``, and it answers one JSON
  line. The live check asks for NO app, so it never looks into a Word the
  developer has open.
* ``office-live`` is left out of backups, and the doctor asks the child.
* 32-b: the one save the child may make is PowerPoint's ``SaveCopyAs``, and
  only inside ``_keep_copy`` (the copy of a deck kept before a slide is
  removed). It never saves the deck itself.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

from iron_jarvis.documents import office_live as O

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "iron_jarvis"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_only_the_two_workers_import_the_windows_bridge():
    rx = re.compile(r"^\s*(?:import|from)\s+(?:pythoncom|win32com|pywintypes)\b", re.M)
    hits = sorted(p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py") if rx.search(_text(p)))
    assert hits == ["excel_worker.py", "office_worker.py"], hits
    top = _text(SRC / "office_worker.py").split("def _com()")[0]
    assert not rx.search(top), "the bridge is imported inside functions, so the pure helpers load anywhere"
    daemon_side = _text(SRC / "documents" / "office_live.py")
    assert "office_worker" not in re.sub(r'"""[\s\S]*?"""', "", daemon_side).replace('"iron_jarvis.office_worker"', ""), \
        "the daemon side starts the child; it never imports it"


_NEVER_CALLED = {"DispatchEx", "EnsureDispatch", "Save", "SaveAs", "SaveAs2", "SaveCopyAs", "Close", "Open", "Quit",
                 "Add", "Activate", "PrintOut", "Run"}
_NEVER_SET = {"TrackRevisions", "Saved", "Visible", "DisplayAlerts", "ScreenUpdating"}


def _copies_kept_in(tree: ast.AST) -> "list[str]":
    """The functions that call ``SaveCopyAs`` (32-b: only ``_keep_copy``)."""
    return sorted(
        fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
        for n in ast.walk(fn)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "SaveCopyAs"
    )


def test_the_child_never_starts_opens_saves_or_closes_and_never_switches_track_changes():
    tree = ast.parse(_text(SRC / "office_worker.py"))
    assert _copies_kept_in(tree) == ["_keep_copy"], "a copy is saved in one place only, before a removal"
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name == "SaveCopyAs":
                continue  # the one place, pinned above
            called.add(name)
            if name == "Dispatch":
                assert node.args and not isinstance(node.args[0], ast.Constant), "Dispatch(<a program's name>) would start it"
            if name == "GetObject":
                assert isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "rot", \
                    "only the table of running objects is asked: GetObject(path) would open the file"
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute):
                    # 32-b: a paragraph's bullet is shown or hidden on Undo
                    # (``<format>.Bullet.Visible``); a program's window never is.
                    bullet = t.attr == "Visible" and isinstance(t.value, ast.Attribute) and t.value.attr == "Bullet"
                    assert bullet or t.attr not in _NEVER_SET, f"the child sets {t.attr}"
    assert not (called & _NEVER_CALLED), called & _NEVER_CALLED
    assert "GetActiveObject" in called, "it attaches to what is running"


def test_the_frozen_app_can_start_the_child(monkeypatch):
    entry = _text(ROOT / "packaging" / "ironjarvis_entry.py")
    assert 'OFFICE_WORKER_SUBCOMMAND = "office-worker"' in entry and "from iron_jarvis.office_worker import main as office_main" in entry
    assert "if argv == [OFFICE_WORKER_SUBCOMMAND]:" in entry
    cli = _text(SRC / "daemon" / "cli.py")
    assert '@app.command("office-worker", hidden=True)' in cli and "from ..office_worker import main as office_main" in cli
    assert O.WORKER_SUBCOMMAND == "office-worker"
    spec = _text(ROOT / "packaging" / "ironjarvis.spec")
    assert '"pythoncom"' in spec and '"win32com.client"' in spec
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert O._worker_argv() == [sys.executable, "office-worker"]
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert O._worker_argv() == [sys.executable, "-m", "iron_jarvis.office_worker"]
    live_src = _text(SRC / "documents" / "office_live.py")
    assert "procs.spawn(" in live_src and "procs.kill_tree(" in live_src, "the child starts through core/procs, bounded"


def test_the_child_answers_one_json_line_without_looking_at_any_app():
    """The child really starts and answers; asked for no app, it touches none."""
    from iron_jarvis.core import procs

    result = procs.run(O._worker_argv(), timeout=60, input=json.dumps({"op": "now", "apps": []}).encode("utf-8"))
    assert not result.timed_out
    lines = (result.stdout or b"").decode("utf-8").strip().splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    if sys.platform == "win32":
        assert out == {"ok": True}, out
    else:
        assert out["code"] == "not_windows"


def test_the_kept_folder_is_left_out_of_backups_and_the_doctor_asks_the_child():
    m = _text(SRC / "maintenance.py")
    assert 'office_live_dir = (home / "office-live").resolve()' in m
    assert '"office-live"' in m and "office_live_dir," in m and "excluded_resolved_dirs" in m
    doc = _text(SRC / "onboarding" / "doctor.py")
    assert "    check_live_word,\n" in doc and '_ask_worker({"op": "now", "apps": ["word"]}, 20)' in doc
    # 32-b: and one for PowerPoint, which asks the child about PowerPoint.
    assert "    check_live_powerpoint,\n" in doc and '"apps": ["powerpoint"]}, 20)' in doc
    assert O.DIRNAME == "office-live"


def test_the_routes_answer_in_front_and_undo_by_the_kind():
    docs = _text(SRC / "daemon" / "routes" / "documents.py")
    assert '@app.get("/office/live/now")' in docs
    undo = _text(SRC / "daemon" / "routes" / "undo.py")
    assert 'elif journal_kind == "office_live_restore":' in undo and O.UNDO_KIND == "office_live_restore"
    settings = _text(SRC / "daemon" / "routes" / "settings.py")
    assert '"excel_live_restore", "office_live_restore"' in settings, "a change card's Undo finds its change"


@pytest.mark.parametrize("op", ["look", "plan", "apply"])
def test_a_program_that_is_not_word_or_powerpoint_is_refused(op):
    """32-b: PowerPoint is worked in; any other program is still refused,
    before the child asks Windows for anything. (An Undo goes to the program
    its own record names: tests/test_leap32b_slides_live.py.)"""
    from iron_jarvis import office_worker as W

    assert W.answer({"op": op, "app": "keynote"})["code"] == "bad_request"
    assert set(W.APPS) == {"word", "powerpoint"}
