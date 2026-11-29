"""Project folder tasks (POST /projects/{id}/task) + Docker OSType gate."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app


def _mk_project(client, tmp_path, with_root=True):
    body = {"name": "Acme"}
    if with_root:
        root = tmp_path / "acme"
        root.mkdir(exist_ok=True)
        body["root"] = str(root)
    return client.post("/projects", json=body).json()


def _wait_done(client, sid, seconds=15):
    deadline = time.time() + seconds
    while time.time() < deadline:
        res = client.get(f"/sessions/{sid}").json()
        status = (res.get("session") or res).get("status", "")
        if status in ("completed", "failed", "cancelled"):
            return status
        time.sleep(0.2)
    return "timeout"


def test_project_task_chat_output_runs_tagged_session(tmp_path):
    # `with` keeps the app loop alive so the _spawn_bg session actually runs
    # (a bare TestClient tears the loop down per-request -> cancelled).
    with TestClient(create_app(str(tmp_path))) as client:
        p = _mk_project(client, tmp_path)
        r = client.post(
            f"/projects/{p['id']}/task",
            json={"text": "summarize this folder", "output": "chat"},
        )
        assert r.status_code == 200
        view = r.json()
        assert view["project_id"] == p["id"]
        assert view["output"] == "chat"
        assert "target_path" not in view
        assert "summary IS the deliverable" in view["task"]
        assert _wait_done(client, view["id"]) == "completed"  # mock runs instantly


def test_project_task_file_output_composes_target(tmp_path):
    with TestClient(create_app(str(tmp_path))) as client:
        p = _mk_project(client, tmp_path)
        r = client.post(
            f"/projects/{p['id']}/task",
            json={"text": "inventory the files", "output": "xlsx", "filename": "inventory"},
        )
        assert r.status_code == 200
        view = r.json()
        assert view["target_path"].endswith("inventory.xlsx")  # absolute, for the UI
        # The prompt names the deliverable (relative — the folder IS the cwd).
        assert "write_document" in view["task"] and "inventory.xlsx" in view["task"]
        _wait_done(client, view["id"])  # let the bg session settle before teardown


def test_project_task_guards(tmp_path):
    with TestClient(create_app(str(tmp_path))) as client:
        no_root = client.post("/projects", json={"name": "Rootless"}).json()
        # File deliverable without a folder is refused honestly.
        r = client.post(
            f"/projects/{no_root['id']}/task", json={"text": "report", "output": "pdf"}
        )
        assert r.status_code == 400 and "folder" in r.json()["detail"]
        # Chat output works without a root.
        ok = client.post(
            f"/projects/{no_root['id']}/task", json={"text": "hello", "output": "chat"}
        )
        assert ok.status_code == 200
        _wait_done(client, ok.json()["id"])
        # Bad output value / empty text / unknown project.
        assert (
            client.post(
                f"/projects/{no_root['id']}/task", json={"text": "x", "output": "exe"}
            ).status_code
            == 400
        )
        assert (
            client.post(f"/projects/{no_root['id']}/task", json={"text": "  "}).status_code
            == 400
        )
        assert client.post("/projects/nope/task", json={"text": "x"}).status_code == 404


def test_session_grant_lifts_ask_but_never_deny():
    """A per-session grant turns 'ask' into allow for THIS run; a hard 'deny'
    is never lifted (safety floor)."""
    from iron_jarvis.tools.permissions import PermissionEngine

    eng = PermissionEngine(
        {"shell": "ask", "danger": "deny", "read_file": "allow"}, ask_resolver=None
    )
    # Headless (no resolver): ask normally denies...
    assert eng.authorize("shell", {}).allowed is False
    # ...but a session grant allows it.
    assert eng.authorize("shell", {}, session_allow={"shell"}).allowed is True
    # A hard deny stays denied even if granted.
    assert eng.authorize("danger", {}, session_allow={"danger"}).allowed is False
    # Allow is unaffected.
    assert eng.authorize("read_file", {}, session_allow=set()).allowed is True


def test_project_task_runs_in_folder_with_grant(tmp_path):
    """A project-with-folder task runs IN the folder (workspace == root) and
    carries the bundled grant."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.config import load_config
    from iron_jarvis.core.models import Session as SessionModel
    from sqlmodel import select

    with TestClient(create_app(str(tmp_path))) as client:
        p = _mk_project(client, tmp_path)
        r = client.post(
            f"/projects/{p['id']}/task",
            json={"text": "list files", "output": "chat", "allow_tools": ["shell", "read_file"]},
        )
        sid = r.json()["id"]
        _wait_done(client, sid)
        from iron_jarvis.core.db import open_db

        engine = open_db(load_config(str(tmp_path)).db_path)
        with session_scope(engine) as db:
            row = db.exec(select(SessionModel).where(SessionModel.id == sid)).first()
        assert row.workspace_path == p["root"]  # ran IN the project folder
        import json as _json

        assert set(_json.loads(row.allow_tools_json)) == {"shell", "read_file"}


def test_task_plan_honest_offline(tmp_path):
    with TestClient(create_app(str(tmp_path))) as client:
        p = _mk_project(client, tmp_path)
        r = client.post(f"/projects/{p['id']}/task/plan", json={"text": "make a chart"})
        assert r.status_code == 200
        body = r.json()
        assert body["tools"] == []  # no real model -> honest empty bundle
        assert "note" in body
        assert client.post("/projects/nope/task/plan", json={"text": "x"}).status_code == 404


def test_artifacts_by_session_filter(tmp_path):
    from iron_jarvis.core.config import load_config
    from iron_jarvis.core.db import open_db

    client = TestClient(create_app(str(tmp_path)))
    engine = open_db(load_config(str(tmp_path)).db_path)
    # Simulate a session generating an artifact.
    from iron_jarvis.platform import build_platform

    plat = build_platform(str(tmp_path))
    plat.artifacts.save("report", "hello", filename="report.md", session_id="sess-x")
    plat.artifacts.save("other", "x", filename="o.md", session_id="sess-y")

    got = client.get("/artifacts?session_id=sess-x").json()
    assert got["session_id"] == "sess-x"
    assert [a["name"] for a in got["artifacts"]] == ["report"]
    # No filter -> the legacy names list.
    assert "artifacts" in client.get("/artifacts").json()


def test_docker_sandbox_requires_linux_daemon(tmp_path, monkeypatch):
    """A Windows-containers daemon answers fine but can't run the Linux sandbox
    image — available() must say False (this exact lie failed CI). 29-a: the
    engine's own program answers ``info --format {{.OSType}}`` (a fake engine
    on PATH here)."""
    from iron_jarvis.sandbox.docker_runtime import DockerSandbox
    from iron_jarvis.sandbox.policy import SandboxPolicy
    from tests import _sealed_room_fake as F

    for os_type, expected in (("windows", False), ("linux", True)):
        eng = F.install(tmp_path, monkeypatch)  # a fresh remembered answer each time
        eng.set("ostype", text=os_type)
        assert DockerSandbox(SandboxPolicy()).available() is expected
