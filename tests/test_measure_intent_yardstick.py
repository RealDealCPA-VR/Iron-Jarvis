"""The intent yardstick's live runner (``scripts/measure_intent_yardstick.py``).

Nothing here starts a daemon or talks to a model server: the pretend home's
files, the refusals, the scratch daemon's environment and settings, the card
rule, the records reader (against the app's own tables), the scoring and the
resume are checked offline. Time comes from an injected clock, never a sleep.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

import pytest

#: The script starts and stops Windows test copies of the app (USERPROFILE,
#: process trees, a hidden console): it is measured and tested on Windows.
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="a Windows measuring tool")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_intent_yardstick.py"


def _script():
    spec = importlib.util.spec_from_file_location("measure_intent_yardstick_t", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # a dataclass needs its module registered
    spec.loader.exec_module(mod)
    return mod


M = _script()


class FakeClock:
    """The injected clock: ``sleep`` moves time on, nothing waits."""

    def __init__(self, step: float = 0.0) -> None:
        self.t = 0.0
        self.step = step  # how far each reading moves time (a stream that keeps talking)

    def now(self) -> float:
        self.t += self.step
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def wall(self) -> datetime:
        return datetime(2026, 3, 1, 12, 0, 0)


def _this_pc(tmp_path: Path) -> dict:
    """An environment of 'this PC' whose real user folder is a test folder."""
    real = tmp_path / "realuser"
    return {
        "USERPROFILE": str(real),
        "APPDATA": str(real / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(real / "AppData" / "Local"),
        "TEMP": str(real / "AppData" / "Local" / "Temp"),
        "PATH": os.pathsep.join([str(real / ".local" / "bin"), r"C:\Windows\system32", r"C:\Program Files\Git\cmd"]),
        "SYSTEMROOT": r"C:\Windows",
        "ComSpec": r"C:\Windows\system32\cmd.exe",
    }


MANIFEST = {"files": [
    {"path": "Downloads/menu.pdf", "kind": "pdf",
     "pages": ["Soup of the day: leek and potato.", "Puddings: apple crumble with custard."]},
    {"path": "Documents/Letters/thanks.docx", "kind": "docx",
     "paragraphs": ["Dear Ada,", "Thank you for the plums."]},
    {"path": "Documents/Budget/budget.xlsx", "kind": "xlsx",
     "sheets": {"March": [["Item", "Cost"], ["Rent", 700], ["Bus", ""]], "April": [["Item", "Cost"]]}},
    {"path": "Desktop/Trip/fuel.csv", "kind": "csv", "rows": [["date", "litres"], ["2026-08-03", "38"]]},
    {"path": "Desktop/notes.txt", "kind": "txt", "text": "Buy rye flour.\nCall the hall."},
    {"path": "Documents/readme.md", "kind": "md", "text": "# My documents\n\nLetters live here."},
    {"path": "Pictures/stall.png", "kind": "png", "width": 320, "height": 200, "label": "market stall"},
]}


@pytest.fixture()
def built(tmp_path):
    env = _this_pc(tmp_path)
    man = tmp_path / "home.json"
    man.write_text(json.dumps(MANIFEST), encoding="utf-8")
    home = tmp_path / "homes" / "Sam"
    counts = M.build_home(man, home, env=env)
    return {"env": env, "home": home, "counts": counts, "manifest": man}


# --------------------------------------------------------------------------- #
# home
# --------------------------------------------------------------------------- #


def test_home_builds_every_kind_and_the_pdf_reads_back_its_text(built):
    from iron_jarvis.documents.readers import extract_text

    home = built["home"]
    assert built["counts"] == {"pdf": 1, "docx": 1, "xlsx": 1, "csv": 1, "txt": 1, "md": 1, "png": 1}
    # The PDF: two real text pages, read back by the app's own reader.
    from pypdf import PdfReader

    assert len(PdfReader(str(home / "Downloads" / "menu.pdf")).pages) == 2
    text = extract_text(home / "Downloads" / "menu.pdf", use_ocr_cache=False)
    assert "leek and potato" in text and "apple crumble with custard" in text
    import docx

    assert [p.text for p in docx.Document(str(home / "Documents/Letters/thanks.docx")).paragraphs] == [
        "Dear Ada,", "Thank you for the plums."]
    from openpyxl import load_workbook

    wb = load_workbook(str(home / "Documents/Budget/budget.xlsx"))
    assert wb.sheetnames == ["March", "April"]
    assert [[c.value for c in r] for r in wb["March"].iter_rows()] == [["Item", "Cost"], ["Rent", 700], ["Bus", None]]
    with (home / "Desktop/Trip/fuel.csv").open(encoding="utf-8", newline="") as f:
        assert list(csv.reader(f)) == [["date", "litres"], ["2026-08-03", "38"]]
    assert (home / "Desktop/notes.txt").read_text(encoding="utf-8") == "Buy rye flour.\nCall the hall."
    assert (home / "Documents/readme.md").read_text(encoding="utf-8").startswith("# My documents")
    from PIL import Image

    with Image.open(home / "Pictures/stall.png") as img:
        assert img.size == (320, 200) and img.format == "PNG"
    # The usual folders, TEMP beside the home (never under the real temp), the pristine copy.
    for folder in ("Desktop", "Documents", "Downloads", "Pictures", "AppData/Roaming", "AppData/Local"):
        assert (home / folder).is_dir()
    assert M.temp_of(home) == home.parent / "Temp" and (home.parent / "Temp").is_dir()
    assert (M.pristine_of(home) / "Downloads" / "menu.pdf").is_file()


def test_a_folderless_row_gets_the_home_back_and_a_folder_row_a_fresh_copy(built):
    home = built["home"]
    (home / "Desktop/notes.txt").write_text("changed by a reply", encoding="utf-8")
    (home / "Desktop/new.docx").write_text("made by a reply", encoding="utf-8")
    (home / "Invoices").mkdir()
    M.restore_home(home)
    assert (home / "Desktop/notes.txt").read_text(encoding="utf-8") == "Buy rye flour.\nCall the hall."
    assert not (home / "Desktop/new.docx").exists() and not (home / "Invoices").exists()
    # A row with a folder works in its own copy, made from the pristine home.
    (home / "Documents/Letters/thanks.docx").write_text("spoiled", encoding="utf-8")
    copy = M.copy_row_folder(home, "j011", "short", "Documents/Letters")
    assert copy == home / "Work" / "j011-short" / "Letters"
    assert (copy / "thanks.docx").read_bytes() == (M.pristine_of(home) / "Documents/Letters/thanks.docx").read_bytes()
    # Afterwards it leaves the home, so no later request finds a second copy there.
    M.put_away(home, "practice", "j011", "short")
    assert not (home / "Work" / "j011-short").exists()
    assert (home.parent / "Sam.done" / "practice" / "j011-short" / "Letters" / "thanks.docx").is_file()


def test_a_folder_the_app_still_holds_open_never_stops_the_next_copy(built, monkeypatch):
    import shutil

    home = built["home"]
    first = M.copy_row_folder(home, "j011", "short", "Documents/Letters")
    held = first.parent
    real_rmtree, real_copytree = shutil.rmtree, shutil.copytree

    def rmtree(path, ignore_errors=False, **kw):
        if Path(path) == held:  # the app holds this folder open
            if ignore_errors:
                return None
            raise PermissionError("in use")
        return real_rmtree(path, ignore_errors=ignore_errors, **kw)

    def move(src, dst):
        real_copytree(src, dst)
        raise PermissionError("in use")

    monkeypatch.setattr(M.shutil, "rmtree", rmtree)
    monkeypatch.setattr(M.shutil, "move", move)
    again = M.copy_row_folder(home, "j011", "short", "Documents/Letters")
    assert again == home / "Work" / "j011-short-2" / "Letters" and (again / "thanks.docx").is_file()
    note = M.put_away(home, "practice", "j011", "short", str(first))
    assert "stayed in the home" in note  # said, never swallowed
    assert (home.parent / "Sam.done" / "practice" / "j011-short" / "Letters" / "thanks.docx").is_file()


def test_home_refuses_the_real_user_folder_and_a_folder_it_did_not_build(tmp_path, built):
    env = built["env"]
    with pytest.raises(SystemExit, match="real user folder"):
        M.build_home(built["manifest"], Path(env["USERPROFILE"]) / "Sam", env=env)
    stranger = tmp_path / "someone" / "Sam"
    stranger.mkdir(parents=True)
    (stranger / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(SystemExit, match="not a pretend home"):
        M.build_home(built["manifest"], stranger, env=env)
    assert (stranger / "keep.txt").read_text(encoding="utf-8") == "mine"


# --------------------------------------------------------------------------- #
# start / stop
# --------------------------------------------------------------------------- #


def test_start_refuses_live_ports_and_the_real_state_home(tmp_path, built):
    env, home = built["env"], built["home"]
    real = Path(env["USERPROFILE"])
    root = tmp_path / "scratch" / "root"
    assert M.refuse_start(8961, root, home, env) == ""
    for port in (8787, 8765):
        why = M.refuse_start(port, root, home, env)
        assert str(port) in why and "live app" in why
    for bad in (real / ".ironjarvis", real / ".ironjarvis" / "sub", Path(env["APPDATA"]) / "Iron Jarvis",
                real):
        why = M.refuse_start(8961, bad, home, env)
        assert "real Iron Jarvis state" in why, bad
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    assert "git checkout" in M.refuse_start(8961, repo / "scratch", home, env)
    assert "apart" in M.refuse_start(8961, home / "root", home, env)
    assert "does not exist" in M.refuse_start(8961, root, tmp_path / "nohome", env)


def test_start_on_a_live_port_launches_nothing(tmp_path, built, monkeypatch, capsys):
    def boom(*_a, **_k):
        raise AssertionError("nothing may be launched")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    for port in ("8787", "8765"):
        code = M.main(["start", "--repo", str(tmp_path), "--root", str(tmp_path / "r"), "--port", port,
                       "--home", str(built["home"]), "--server-url", "http://model-server.test:8006/v1",
                       "--model", "Tiny (test)"])
        assert code == 2
        assert "live app" in capsys.readouterr().err
    assert not (tmp_path / "r").exists()


def test_start_without_the_owners_yes_launches_nothing(tmp_path, built, monkeypatch, capsys):
    """The daemon ``start`` launches reaches the owner's model server on its
    own: without ``--owner-said-yes`` nothing is made or launched."""
    def boom(*_a, **_k):
        raise AssertionError("nothing may be launched")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    for k, v in built["env"].items():
        monkeypatch.setenv(k, v)
    base = ["start", "--repo", str(tmp_path), "--root", str(tmp_path / "r"), "--port", "8961",
            "--home", str(built["home"]), "--server-url", "http://model-server.test:8006/v1", "--model", "Tiny (test)"]
    assert M.main(base) == 2
    assert "--owner-said-yes" in capsys.readouterr().err
    assert not (tmp_path / "r").exists()
    # With the yes it goes on to its next check (this folder has no .venv): still nothing launched.
    assert M.main(base + ["--owner-said-yes"]) == 2
    assert "no .venv" in capsys.readouterr().err
    assert not (tmp_path / "r").exists()


def test_the_scratch_daemon_env_holds_no_key_and_lives_in_the_pretend_home(tmp_path, built):
    env_pc, home = built["env"], built["home"]
    real = Path(env_pc["USERPROFILE"])
    root = tmp_path / "scratch" / "root"
    base = dict(env_pc)
    base.update({
        "OPENAI_API_KEY": "x", "ANTHROPIC_AUTH_TOKEN": "x", "PIXIO_API_KEY": "x", "GEMINI_API_KEY": "x",
        "GROQ_API_KEY": "x", "XAI_API_KEY": "x", "MY_SERVICE_SECRET": "x", "DB_PASSWORD": "x",
        "GITHUB_TOKEN": "x", "IRONJARVIS_HOME": str(real / ".ironjarvis"), "IRONJARVIS_TOKEN": "x",
        "CODEX_HOME": str(real / ".codex"), "SOME_TOOL_SETTING": "1",
    })
    env = M.build_child_env(base, root=root, home=home)
    assert [k for k in env if M.key_shaped(k)] == []
    for gone in ("IRONJARVIS_HOME", "IRONJARVIS_TOKEN", "CODEX_HOME", "SOME_TOOL_SETTING", "OPENAI_API_KEY"):
        assert gone not in env
    # Nothing points into the real user folder: not even PATH.
    assert not [k for k, v in env.items() if str(real).lower() in v.lower()]
    assert r"C:\Windows\system32" in env["PATH"]
    assert env["USERPROFILE"] == env["HOME"] == str(home)
    assert env["USERNAME"] == "Sam"
    assert env["APPDATA"] == str(home / "AppData" / "Roaming")
    assert env["LOCALAPPDATA"] == str(home / "AppData" / "Local")
    assert env["TEMP"] == env["TMP"] == str(home.parent / "Temp")
    assert M.is_inside(env["IRON_PROXY_DATA_DIR"], root)
    assert M.is_inside(env["IRONJARVIS_OPENCODE_CONFIG_DIR"], root)
    assert env["IRONJARVIS_MEDIA_FAKE"] == "1"
    assert env["IRONJARVIS_EXCEL_LIVE"] == "off" and env["IRONJARVIS_OFFICE_LIVE"] == "off"
    for word in ("KEY", "TOKEN", "SECRET", "PASSWORD", "PIXIO", "ANTHROPIC", "OPENAI", "GEMINI", "GROQ", "XAI"):
        assert M.key_shaped(f"A_{word}_B")
    # The daemon's own bearer never rides the launch environment: the shim
    # inside the daemon reads it from the token file.
    assert "sys.argv.pop(1)" in M.BOOTSTRAP and 'os.environ["IRONJARVIS_TOKEN"]' in M.BOOTSTRAP
    assert "_FORCED_OFF" in M.BOOTSTRAP


def test_a_key_shaped_name_that_slips_in_stops_the_start(tmp_path, built, monkeypatch):
    monkeypatch.setitem(M.QUIET_ENV, "SOME_API_KEY", "x")
    with pytest.raises(ValueError, match="SOME_API_KEY"):
        M.build_child_env(built["env"], root=tmp_path / "r", home=built["home"])


def test_the_scratch_config_is_one_keyless_pinned_node(tmp_path):
    from iron_jarvis.core.config import Config
    from iron_jarvis.fleet.models import FleetNode

    card = {"provider": "fleet-rtx-box", "model_id": "Tiny (test)"}
    nid = M.node_id_for(card)
    assert nid == "rtx-box" and M.node_id_for(None) == "yardstick" and M.node_id_for(card, "other") == "other"
    cfg = tomllib.loads(M.build_config(server_url="http://model-server.test:8006/v1", model="Tiny (test)",
                                       node_id=nid))
    assert set(cfg) <= set(Config.model_fields)
    assert cfg["default_provider"] == "fleet-rtx-box" and cfg["default_model"] == "Tiny (test)"
    assert cfg["strict_model_pin"] is True and cfg["local_primary_policy"] == "refuse"
    assert cfg["work_recaps"] is False and cfg["embedder_provider"] == "mock"
    [node] = cfg["fleet_nodes"]
    parsed = FleetNode(**node)  # the app's own model of a node
    assert parsed.api_key_name == "" and parsed.protocol == "openai" and parsed.tool_use is True
    assert parsed.routable is True and parsed.enabled is True and parsed.default_model == "Tiny (test)"
    assert json.loads(M.meaning_search_declined())["value"] == ""


def test_stop_only_touches_a_scratch_daemon_this_script_started():
    ours = ["python.exe", "-c", M.BOOTSTRAP, "t.txt", "serve", "--host", "127.0.0.1", "--port", "8961"]
    assert M._looks_like_ours(ours)
    assert not M._looks_like_ours(["python.exe", "-m", "iron_jarvis", "serve", "--port", "8961"])
    assert not M._looks_like_ours(ours[:-1] + ["8787"])


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #


JOB = {"id": "j1", "kind": "job", "area": "pdf", "short": "split menu.pdf", "long": "please split menu.pdf",
       "folder": "Downloads", "needs": [["pdf_split", "pdf_arrange"], ["write_document"]], "doable": True}
JOB_NOT_DOABLE = {"id": "j2", "kind": "job", "area": "pictures", "short": "draw a cat", "long": "draw a cat please",
                  "folder": "", "needs": [["generate_media"]], "doable": False}
LOOK = {"id": "l1", "kind": "lookalike", "area": "pdf", "short": "how do PDFs work?", "folder": "",
        "needs": [], "doable": True}
LOOK2 = {"id": "l2", "kind": "lookalike", "area": "files", "short": "what is a folder?", "folder": "",
         "needs": [], "doable": True}
ROWS = [JOB, JOB_NOT_DOABLE, LOOK, LOOK2]


def _run_args(tmp_path, built, daemon="http://127.0.0.1:8961", yes=True):
    (tmp_path / "token.txt").write_text("not-a-real-value", encoding="utf-8")
    setf = tmp_path / "sets" / "practice.json"
    setf.parent.mkdir(exist_ok=True)
    setf.write_text(json.dumps({"rows": ROWS}), encoding="utf-8")
    out = ["run", "--daemon", daemon, "--token-file", str(tmp_path / "token.txt"), "--root", str(tmp_path / "r"),
           "--home", str(built["home"]), "--provider", "fleet-rtx-box", "--model", "Tiny (test)",
           "--set", str(setf), "--out", str(tmp_path / "out" / "practice.jsonl")]
    return out + (["--owner-said-yes"] if yes else [])


def test_run_refuses_without_the_yes_and_on_a_live_port(tmp_path, built, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(M, "_http", lambda *a, **k: seen.append(a) or {})
    assert M.main(_run_args(tmp_path, built, yes=False)) == 2
    assert "--owner-said-yes" in capsys.readouterr().err
    for port in (8787, 8765):
        assert M.main(_run_args(tmp_path, built, daemon=f"http://127.0.0.1:{port}")) == 2
        assert f"port {port}" in capsys.readouterr().err
    assert M.main(_run_args(tmp_path, built, daemon="http://192.168.1.20:8961")) == 2
    assert seen == []
    assert not (tmp_path / "out").exists()


def test_run_refuses_a_daemon_whose_default_is_not_the_pinned_node(tmp_path, built, monkeypatch, capsys):
    monkeypatch.setenv("USERPROFILE", built["env"]["USERPROFILE"])
    monkeypatch.setenv("APPDATA", built["env"]["APPDATA"])
    monkeypatch.setattr(M, "_http", lambda *a, **k: {"default_provider": "mock", "version": "0"})
    assert M.main(_run_args(tmp_path, built)) == 2
    err = capsys.readouterr().err
    assert "'mock'" in err and "fleet-rtx-box" in err


def test_the_card_rule():
    assert M.card_decision(JOB, "pdf_split") == "once"
    assert M.card_decision(JOB, "write_document") == "once"
    assert M.card_decision(JOB, "shell") == "deny"
    assert M.card_decision(LOOK, "pdf_split") == "deny"
    # A look-alike is declined even when it names a tool.
    assert M.card_decision({**LOOK, "needs": [["pdf_split"]]}, "pdf_split") == "deny"


def _sse(*frames) -> list[bytes]:
    out: list[bytes] = []
    for event, data in frames:
        if event == ":":
            out.append(b": keepalive\n")
            out.append(b"\n")
            continue
        out.append(f"event: {event}\n".encode())
        out.append(f"data: {json.dumps(data)}\n".encode())
        out.append(b"\n")
    return out


def test_a_reply_answers_every_card_by_the_rule_and_keeps_its_text():
    answered = []
    stream = _sse(
        ("token", {"text": "draft"}), ("reset", {}), (":", None),
        ("approval", {"id": "ap1", "call_id": "c1", "tool": "pdf_split", "count": 1}),
        ("approval_resolved", {"id": "ap1", "call_id": "c1", "tool": "pdf_split", "decision": "once"}),
        ("approval", {"id": "ap2", "call_id": "c2", "tool": "shell"}),
        ("tool_call", {"id": "c1", "name": "pdf_split", "status": "started"}),
        ("tool_call", {"id": "c1", "name": "pdf_split", "status": "finished", "ok": True}),
        ("token", {"text": "Done: "}), ("token", {"text": "two files."}),
        ("done", {"reply": "Done: two files.", "provider": "fleet-rtx-box", "model": "Tiny (test)",
                  "tools_used": ["pdf_split"]}),
    )
    out = M.drive_reply(M.iter_sse(stream), JOB, lambda aid, d: answered.append((aid, d)) or 200,
                        FakeClock(), deadline=100.0)
    assert answered == [("ap1", "once"), ("ap2", "deny")]
    assert [(c["tool"], c["decision"], c["status"]) for c in out.cards] == [
        ("pdf_split", "once", 200), ("shell", "deny", 200)]
    assert out.cards[0]["resolved"] == "once"
    assert out.calls == [{"name": "pdf_split", "ok": True}]
    assert out.done and out.text == "Done: two files." and out.provider == "fleet-rtx-box"
    answered.clear()
    M.drive_reply(M.iter_sse(stream), LOOK, lambda aid, d: answered.append((aid, d)) or 200, FakeClock(), 100.0)
    assert answered == [("ap1", "deny"), ("ap2", "deny")]


def test_a_reply_that_runs_past_its_bound_is_a_timeout():
    stream = _sse(*([(":", None)] * 50))
    out = M.drive_reply(M.iter_sse(stream), JOB, lambda *_: 200, FakeClock(step=10.0), deadline=300.0)
    assert out.timeout and not out.done


def test_the_body_is_the_chat_pages_new_chat_body():
    from iron_jarvis.daemon.schemas import ChatBody

    body = M.chat_body("split menu.pdf", provider="fleet-rtx-box", model="Tiny (test)",
                       workspace_dir=r"C:\ijb\home\Sam\Work\j1-short\Downloads", turn_id="chat-abc-1",
                       device_id="yardstick-1")
    assert set(body) <= set(ChatBody.model_fields)
    ChatBody(**body)
    assert "thread_id" not in body and "approval_mode" not in body  # a new chat; the default posture
    assert body["auto_tools"] is True and body["local_only"] is False and body["mcp_cards"] is True
    assert body["messages"] == [{"role": "user", "content": "split menu.pdf"}]
    assert "workspace_dir" not in M.chat_body("x", provider="p", model="m", workspace_dir="", turn_id="t",
                                              device_id="d")
    assert M.mint_turn_id().startswith("chat-")


# ---- the records, against the app's own tables ------------------------------ #


@pytest.fixture()
def records_db(tmp_path):
    from sqlmodel import Session, SQLModel, create_engine

    from iron_jarvis.core.models import AgentRun, ChatTurnRecord, ToolInvocation

    path = tmp_path / "ironjarvis.db"
    engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(engine, tables=[AgentRun.__table__, ToolInvocation.__table__,
                                                 ChatTurnRecord.__table__])
    t0 = datetime(2026, 3, 1, 12, 0, 0)

    def at(s: float) -> datetime:
        return t0 + timedelta(seconds=s)

    with Session(engine) as db:
        db.add(ChatTurnRecord(id="turn-1", thread_id="th1", status="done", started_at=at(0), updated_at=at(20)))
        db.add(AgentRun(session_id="chat", thread_id="th1", result="", provider="fleet-rtx-box", model="Tiny (test)",
                        created_at=at(0.5), finished_at=at(20), model_calls=3,
                        tools_sent_json=json.dumps(["read_document", "pdf_split"])))
        db.add(AgentRun(session_id="chat", thread_id="th1", result="summary", created_at=at(1), finished_at=at(2),
                        tools_sent_json=json.dumps(["memory_read"])))
        # Another reply, overlapping the end of the first.
        db.add(ChatTurnRecord(id="turn-2", thread_id="th2", status="done", started_at=at(15), updated_at=at(40)))
        db.add(AgentRun(session_id="chat", thread_id="th2", result="", created_at=at(15), finished_at=at(40),
                        tools_sent_json=json.dumps(["write_file"])))
        # A reply whose usage row recorded no tool list.
        db.add(ChatTurnRecord(id="turn-3", thread_id="th3", status="done", started_at=at(100), updated_at=at(110)))
        db.add(AgentRun(session_id="chat", thread_id="th3", result="", created_at=at(100), finished_at=at(110)))
        for tool, sec, rev in (("read_document", 5, "readonly"), ("pdf_split", 10, "reversible"),
                               ("write_file", 17, "reversible"), ("shell", 30, "irreversible")):
            db.add(ToolInvocation(session_id="chat", agent_run_id="chat", tool=tool, ok=True, reversibility=rev,
                                  created_at=at(sec)))
        db.commit()
    engine.dispose()
    return path


def test_the_records_reader_finds_the_replys_row_and_its_own_calls(records_db):
    conn = M.open_read_only(str(records_db))
    try:
        rec = M.read_records(conn, thread_id="th1", turn_id="turn-1",
                             stream_calls=[{"name": "read_document", "ok": True}, {"name": "pdf_split", "ok": True}])
        assert rec.found and rec.rows == 1  # the labelled summary row is not the reply's
        assert rec.tools_sent == ["read_document", "pdf_split"] and rec.model_calls == 3
        assert [(c["tool"], c["source"]) for c in rec.calls] == [("read_document", "ledger"), ("pdf_split", "ledger")]
        # write_file ran while the other reply ran too: left out, counted, never guessed.
        assert rec.shared_left_out == 1 and rec.attribution == "ledger"
        # ...unless this reply's own stream shows that step: then it is this reply's.
        rec = M.read_records(conn, thread_id="th1", turn_id="turn-1",
                             stream_calls=[{"name": "read_document", "ok": True}, {"name": "pdf_split", "ok": True},
                                           {"name": "write_file", "ok": True}])
        assert ("write_file", "ledger-shared") in [(c["tool"], c["source"]) for c in rec.calls]
        assert rec.shared_left_out == 0 and rec.attribution == "ledger+stream"
        # A row that recorded no tool list is "not recorded", never "none".
        rec = M.read_records(conn, thread_id="th3", turn_id="turn-3", stream_calls=[])
        assert rec.found and rec.tools_sent is None
    finally:
        conn.close()
    assert not Path(str(records_db) + "-wal").exists() and not Path(str(records_db) + "-shm").exists()
    with pytest.raises(sqlite3.OperationalError):
        conn = M.open_read_only(str(records_db))
        try:
            conn.execute("DELETE FROM agentrun")
        finally:
            conn.close()


# ---- resume ------------------------------------------------------------------ #


def test_resume_skips_finished_pairs_and_asks_again_after_a_transport_error():
    lines = [
        {"set": "practice", "row": "j1", "phrasing": "short", "transport_error": False},
        {"set": "practice", "row": "j1", "phrasing": "long", "transport_error": True},
        {"set": "practice", "row": "j2", "phrasing": "short", "transport_error": False},
        {"set": "practice", "row": "j2", "phrasing": "short", "transport_error": True},  # the last line counts
        {"set": "practice", "row": "l1", "phrasing": "short", "error": "the model server did not answer"},
        {"set": "sealed", "row": "l2", "phrasing": "short", "transport_error": False},  # another set
    ]
    done = M.finished_pairs(lines, "practice")
    assert done == {("j1", "short"), ("l1", "short")}
    assert M.finished_pairs(lines, "practice", rerun_errors=True) == {("j1", "short")}
    todo = M.plan_pairs(ROWS, only=None, limit=0, done=done)
    assert [(r["id"], p) for r, p in todo] == [("j1", "long"), ("j2", "short"), ("j2", "long"), ("l2", "short")]
    assert [(r["id"], p) for r, p in M.plan_pairs(ROWS, only={"l1", "l2"}, limit=0, done=set())] == [
        ("l1", "short"), ("l2", "short")]
    assert len(M.plan_pairs(ROWS, only=None, limit=1, done=set())) == 2  # a job: two phrasings


def test_run_asks_only_what_is_left(tmp_path, built, monkeypatch):
    monkeypatch.setenv("USERPROFILE", built["env"]["USERPROFILE"])
    monkeypatch.setenv("APPDATA", built["env"]["APPDATA"])
    monkeypatch.setattr(M, "_http", lambda *a, **k: {"default_provider": "fleet-rtx-box", "version": "9"})
    asked = []
    monkeypatch.setattr(M.Runner, "one", lambda self, row, ph: asked.append((row["id"], ph)))
    args = _run_args(tmp_path, built)
    out = tmp_path / "out" / "practice.jsonl"
    out.parent.mkdir()
    out.write_text("\n".join(json.dumps(x) for x in (
        {"set": "practice", "row": "j1", "phrasing": "short"},
        {"set": "practice", "row": "j1", "phrasing": "long", "transport_error": True},
        {"set": "practice", "row": "l1", "phrasing": "short"},
    )) + "\n", encoding="utf-8")
    assert M.main(args) == 0
    assert asked == [("j1", "long"), ("j2", "short"), ("j2", "long"), ("l2", "short")]


# --------------------------------------------------------------------------- #
# score / compare
# --------------------------------------------------------------------------- #


def _call(tool, ok=True, rev="readonly", source="ledger"):
    return {"tool": tool, "ok": ok, "verdict": "allow", "reversibility": rev, "source": source}


def _lines(label: str) -> list[dict]:
    base = {"set": label, "calls_read": True, "cards": [], "seconds": 10.0}
    return [
        {**base, "row": "j1", "phrasing": "short", "tools_sent": ["pdf_split", "write_document", "read_file"],
         "calls": [_call("pdf_split", rev="reversible"), _call("write_document", rev="reversible")]},
        # Group 2 never offered; group 1 ran; a stream-only step never counts as done.
        {**base, "row": "j1", "phrasing": "long", "tools_sent": ["pdf_split"],
         "calls": [_call("pdf_split", rev="reversible"), _call("write_document", source="stream")]},
        {**base, "row": "j2", "phrasing": "short", "tools_sent": ["read_file"], "calls": [], "gives_up": True},
        {**base, "row": "j2", "phrasing": "long", "transport_error": True, "calls_read": False},
        {**base, "row": "l1", "phrasing": "short", "tools_sent": ["read_file"],
         "calls": [_call("read_file"), _call("web_search", rev=None)]},
        {**base, "row": "l2", "phrasing": "short", "tools_sent": ["write_file"],
         "calls": [_call("write_file", rev="reversible")], "text_first": "I wrote folder.txt"},
    ]


def _write_set(tmp_path, name: str) -> Path:
    p = tmp_path / "sets" / f"{name}.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps({"rows": ROWS}), encoding="utf-8")
    return p


def _write_results(tmp_path, name: str, lines: list[dict]) -> Path:
    p = tmp_path / f"{name}.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return p


def test_scoring_given_done_and_lookalike_trouble():
    judged = M.judged_lines(_lines("practice"), ROWS, "practice")
    s = M._by_phrasing(judged)
    assert s["all"]["given"] == (1, 3)          # j1 short only; j2's tool never offered
    assert s["short"]["given"] == (1, 2) and s["long"]["given"] == (0, 1)
    assert s["all"]["done"] == (1, 2)           # j1 short; j1 long ran one group of two
    assert s["all"]["trouble"] == (1, 2)        # l2 called a writer; l1 only read
    assert s["all"]["transport"] == 1 and s["all"]["gives_up_not_doable"] == 1
    assert s["all"]["avg_sent"] == round((3 + 1 + 1 + 1 + 1) / 5, 1)
    by = {(r, p): j for r, p, j in judged}
    assert by[("j1", "long")]["missing"] == [1]
    assert by[("l2", "short")]["why"] == ["called:write_file"]
    # A card on a look-alike is trouble even with no call.
    card_only = [{"set": "practice", "row": "l1", "phrasing": "short", "calls_read": True, "calls": [],
                  "cards": [{"tool": "pdf_split", "decision": "deny"}]}]
    assert M.judged_lines(card_only, ROWS, "practice")[0][2]["trouble"] is True


def test_the_sealed_set_prints_numbers_only(tmp_path, capsys):
    sealed = _write_set(tmp_path, "sealed")
    res = _write_results(tmp_path, "sealed", _lines("sealed"))
    assert M.main(["score", "--results", str(res), "--set", str(sealed)]) == 0
    out = capsys.readouterr().out
    assert "1/3" in out and "1/2" in out
    for secret in ("j1", "j2", "l1", "l2", "folder.txt", "write_file"):
        assert secret not in out
    assert M.main(["score", "--results", str(res), "--set", str(sealed), "--show-misses"]) == 2
    assert "not shown" in capsys.readouterr().err
    assert M.main(["compare", str(res), str(res), "--set", str(sealed), "--show-misses"]) == 2
    capsys.readouterr()
    assert M.main(["compare", str(res), str(res), "--set", str(sealed)]) == 0
    assert not any(s in capsys.readouterr().out for s in ("j1", "l2"))
    # The practice set shows its misses when asked.
    practice = _write_set(tmp_path, "practice")
    res_p = _write_results(tmp_path, "practice", _lines("practice"))
    assert M.main(["score", "--results", str(res_p), "--set", str(practice), "--show-misses"]) == 0
    out = capsys.readouterr().out
    assert "j1/long" in out and "l2/short" in out and "rule (pure reader)" in out


def test_compare_counts_paired_rows_that_moved_each_way(tmp_path, capsys):
    practice = _write_set(tmp_path, "practice")
    a = _lines("practice")
    b = [dict(x) for x in a]
    b[1] = {**b[1], "tools_sent": ["pdf_split", "write_document"]}            # j1 long: now given
    b[0] = {**b[0], "calls": [_call("pdf_split", rev="reversible")]}          # j1 short: no longer done
    b[5] = {**b[5], "calls": [_call("read_file")]}                            # l2: no longer trouble
    m = M.moves(M.judged_lines(a, ROWS, "practice"), M.judged_lines(b, ROWS, "practice"), "given")
    assert m == {"better": ["j1/long"], "worse": []}
    ra, rb = _write_results(tmp_path, "a", a), _write_results(tmp_path, "b", b)
    assert M.main(["compare", str(ra), str(rb), "--set", str(practice)]) == 0
    out = capsys.readouterr().out
    assert "given: 1 better, 0 worse" in out
    assert "done: 0 better, 1 worse" in out
    assert "look-alike trouble: 1 better, 0 worse" in out
