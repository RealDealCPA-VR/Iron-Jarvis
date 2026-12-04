"""Next leaps 07-a (D-07.1): the Jarvis browser's sign-ins stay on this PC.

``<home>/jarvis-browser`` holds the kept Edge profile: the cookies and saved
sessions of every site the user signed in to there. One test each:

* no agent file tool reads it (a protected root, refused through the registry);
* no backup holds it;
* no diagnostics the user copies holds it;
* no file from it goes to another computer with an answer.
"""

from __future__ import annotations

import asyncio
import json
import tarfile
from pathlib import Path

from fastapi.testclient import TestClient

from iron_jarvis.agents import reply_files
from iron_jarvis.browser.managed_backend import FOLDER, folder_of, profile_of
from iron_jarvis.core.fs_policy import fs_read_ok, is_protected_path
from iron_jarvis.daemon.app import create_app
from iron_jarvis.maintenance import create_backup
from iron_jarvis.platform import build_platform
from iron_jarvis.tools.base import ToolContext

#: Shaped like nothing real: a marker a test can look for in any output.
MARK = "jarvis-browser-cookie-marker-07a"


def _plant(home: Path) -> Path:
    cookies = profile_of(home) / "Default" / "Network" / "Cookies"
    cookies.parent.mkdir(parents=True, exist_ok=True)
    cookies.write_text(f"portal.example session={MARK}", encoding="utf-8")
    return cookies


def test_no_file_tool_reads_the_kept_profile(tmp_path):
    platform = build_platform(str(tmp_path))
    home = Path(platform.config.home)
    cookies = _plant(home)
    assert folder_of(home).name == FOLDER
    assert is_protected_path(cookies)
    assert fs_read_ok(str(cookies))[0] is False
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws, session_id="s-07a", agent_run_id="r-07a",
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )

    async def go():
        return await platform.registry.invoke(
            "read_document", {"path": str(cookies)}, ctx, platform.permissions,
            session_allow=["read_document"],
        )

    res = asyncio.run(go())
    assert res.ok is False
    assert MARK not in (res.output or "") and MARK not in (res.error or "")


def test_no_backup_holds_the_kept_profile(tmp_path):
    home = tmp_path / ".ironjarvis"
    home.mkdir()
    (home / "config.toml").write_text("", encoding="utf-8")
    _plant(home)
    out = tmp_path / "out" / "backup.tar.gz"
    create_backup(home, out)
    with tarfile.open(out, "r:gz") as tar:
        names = tar.getnames()
        data = b"".join(
            tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()  # type: ignore[union-attr]
        )
    assert any(n.endswith("config.toml") for n in names), names
    assert not [n for n in names if FOLDER in n], names
    assert MARK.encode() not in data


def test_no_diagnostics_holds_the_kept_profile(tmp_path):
    app = create_app(str(tmp_path))
    with TestClient(app) as c:
        home = Path(app.state.platform.config.home)
        _plant(home)
        bodies = [
            c.get(path).text
            for path in ("/health", "/diagnostics", "/diagnostics/reliability", "/diagnostics/errors")
        ]
    blob = "\n".join(bodies)
    assert MARK not in blob
    assert "Cookies" not in blob
    assert json.loads(bodies[0])  # the copy really read something


def test_no_file_from_it_goes_to_another_computer(tmp_path):
    platform = build_platform(str(tmp_path))  # registers this home's protected roots
    home = Path(platform.config.home)
    cookies = _plant(home)
    ok = home / "made.txt"
    ok.write_text("a file the work made", encoding="utf-8")
    picked = reply_files.pick([str(cookies), str(ok)], [home], reply_files.Caps(count=5, each=10**6, total=None))
    assert [p.name for p in picked.files] == ["made.txt"]
    assert ("Cookies", "it is kept on this PC only") in picked.left
