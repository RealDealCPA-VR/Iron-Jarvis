r"""Review of v1.772.0 (high): ``file_search``'s ``root`` and the read gate
never open a path on another computer.

``root`` is the model's own text. It went straight into ``fs_read_ok``, whose
``_canonical`` stripped ``\\?\UNC\`` and then ``resolve()``-d ``\\host\share``
(and ``_within`` ``os.stat``-ed its parents). On Windows that opens an SMB or
WebDAV connection to the host and offers it this PC's sign-in, before any
refusal and with no card; the search then walked the share.

Now:

* ``file_search`` refuses a network or device spelling of ``root`` by its TEXT
  (``tools/base._network_spelling``) before anything is touched;
* ``core/fs_policy`` never resolves or stats a network spelling: another
  computer's share is folded by text (still readable by the user's own doors,
  such as the folder picker and a session on a share), while a share or device
  path that may be THIS PC's own disk is refused by text.

Nothing here opens a network connection: every way in (``Path.resolve``,
``os.stat``, ``os.lstat``, ``os.scandir``, ``os.path.realpath`` / ``isdir`` /
``exists``) is trapped for any path spelled with two leading slashes, and the
trap records the call instead of passing it through.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.core import fs_policy
from iron_jarvis.core.events import EventBus
from iron_jarvis.filesearch.service import FileSearchService
from iron_jarvis.filesearch.tools import FileSearchTool
from iron_jarvis.tools.base import ToolContext

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="opening \\\\host\\share connects to that host on Windows only"
)

REMOTE = [
    "\\\\evil-host\\share",
    "\\\\evil-host\\share\\clients",
    "\\\\?\\UNC\\evil-host\\share",
    "//evil-host/share",
    "//evil-host/share/clients",
    "\\\\.\\UNC\\evil-host\\share\\x",
    "\\\\evil-host@SSL\\DavWWWRoot\\x",
]
DEVICE = [
    "\\\\?\\GLOBALROOT\\Device\\Mup\\evil-host\\share",
    "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\work",
    "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume3\\work",
    "\\\\.\\pipe\\evil",
]
THIS_PC = [
    "\\\\localhost\\C$\\work",
    "\\\\LOCALHOST\\c$\\work",
    "//localhost/C$/work",
    "\\\\127.0.0.1\\C$\\work",
    "\\\\?\\UNC\\localhost\\C$\\work",
    "\\\\kilnpc\\share",
    "\\\\KILNPC.\\share",
]

_TWO_SLASHES = re.compile(r"^[\\/]{2}")
_LOCAL_LONG_FORM = re.compile(r"^[\\/]{2}[?.][\\/][A-Za-z]:")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every call that would open a path spelled with two leading slashes is
    recorded and REFUSED (never passed through); a local path goes on."""
    seen: list[str] = []

    def trapped(real: Any, name: str) -> Any:
        def call(arg: Any, *a: Any, **k: Any) -> Any:
            try:
                text = os.fspath(arg) if not isinstance(arg, int) else ""
            except TypeError:
                text = ""
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            if _TWO_SLASHES.match(text) and not _LOCAL_LONG_FORM.match(text):
                seen.append(f"{name}({text})")
                raise AssertionError(f"{name} opened {text!r}")
            return real(arg, *a, **k)

        return call

    real_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", trapped(real_resolve, "Path.resolve"))
    for mod, name in (
        (os, "stat"),
        (os, "lstat"),
        (os, "scandir"),
        (os, "listdir"),
        (os.path, "realpath"),
        (os.path, "isdir"),
        (os.path, "exists"),
        (os.path, "lexists"),
    ):
        monkeypatch.setattr(mod, name, trapped(getattr(mod, name), f"{mod.__name__}.{name}"))
    monkeypatch.setenv("COMPUTERNAME", "KILNPC")
    monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST", raising=False)
    monkeypatch.setattr(fs_policy, "_CONFIG_REF", None)
    return seen


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "notes.txt").write_text("the quarterly figures\n", encoding="utf-8")
    return root


class _Spied(FileSearchService):
    def __init__(self, roots: list[Path]) -> None:
        super().__init__(roots)
        self.calls: list[Any] = []

    def search(self, query: str, **kw: Any) -> list[dict]:  # type: ignore[override]
        self.calls.append(kw.get("roots"))
        return super().search(query, **kw)


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(
        workspace=tmp_path, session_id="s1", agent_run_id="r1", config=None, event_bus=EventBus(), engine=None
    )


# -- 1. the tool ---------------------------------------------------------------


@pytest.mark.parametrize("root", [*REMOTE, *DEVICE, *THIS_PC])
async def test_file_search_refuses_a_network_root_before_anything_is_opened(
    tree: Path, tmp_path: Path, opened: list[str], root: str
) -> None:
    svc = _Spied([tree])
    tool = FileSearchTool(svc)
    res = await tool.execute({"query": "quarterly", "mode": "content", "root": root}, _ctx(tmp_path))
    assert res.ok is False
    assert "another computer" in (res.error or "") and "nothing was searched" in (res.error or "")
    assert svc.calls == [], "the search ran on a network root"
    assert opened == [], opened


async def test_a_network_root_never_reaches_the_read_gate(
    tree: Path, tmp_path: Path, opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import iron_jarvis.filesearch.tools as FT

    gate: list[str] = []
    monkeypatch.setattr(FT, "fs_read_ok", lambda p: (gate.append(str(p)), (True, ""))[1])
    res = await FileSearchTool(_Spied([tree])).execute(
        {"query": "x", "root": "\\\\?\\UNC\\evil-host\\share"}, _ctx(tmp_path)
    )
    assert res.ok is False and gate == [] and opened == []


async def test_a_local_root_still_searches(tree: Path, tmp_path: Path, opened: list[str]) -> None:
    svc = _Spied([tmp_path / "elsewhere"])
    for root in (str(tree), "\\\\?\\" + str(tree)):
        res = await FileSearchTool(svc).execute(
            {"query": "quarterly", "mode": "content", "root": root}, _ctx(tmp_path)
        )
        assert res.ok, (root, res.error)
        assert res.data["count"] == 1 and "notes.txt" in res.output, root
    assert len(svc.calls) == 2
    assert opened == []


# -- 2. the read gate (defence in depth: other callers pass model text too) -----


@pytest.mark.parametrize("path", REMOTE)
def test_the_read_gate_never_opens_another_computers_share(opened: list[str], path: str) -> None:
    # Another computer's share stays readable by the user's own doors (the
    # folder picker, a session whose folder is on a share): judged by text.
    assert fs_policy.is_protected_path(path) is False
    assert fs_policy.fs_read_ok(path) == (True, "")
    assert fs_policy.fs_path_allowed(path) is True
    assert opened == [], opened


@pytest.mark.parametrize("path", REMOTE)
def test_a_folder_limit_refuses_a_share_without_opening_it(
    opened: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(tmp_path))
    ok, why = fs_policy.fs_read_ok(path)
    assert ok is False and why == fs_policy.READ_REFUSAL_INSTALL
    token = fs_policy.confine_reads([tmp_path])
    try:
        assert fs_policy._read_refusal(path) == fs_policy.CONFINED_REFUSAL  # noqa: SLF001
    finally:
        fs_policy.release_reads(token)
    assert opened == [], opened


@pytest.mark.parametrize("path", DEVICE)
def test_a_device_path_is_refused_by_text(opened: list[str], path: str) -> None:
    assert fs_policy.is_protected_path(path) is True
    assert fs_policy.fs_read_ok(path) == (False, fs_policy.SHARE_REFUSAL)
    assert opened == [], opened


@pytest.mark.parametrize("path", THIS_PC)
def test_a_share_on_this_pc_is_read_like_any_share(opened: list[str], path: str) -> None:
    # The office's file server is often the owner's own PC: a share named by
    # this PC's name or localhost is judged by its text like any other share.
    assert fs_policy.is_protected_path(path) is False
    assert fs_policy.fs_read_ok(path) == (True, "")
    assert opened == [], opened


def test_a_protected_folder_on_any_share_is_refused_by_text(
    opened: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = tmp_path / "home" / "secrets"
    keys.mkdir(parents=True)
    monkeypatch.setattr(fs_policy, "_PROTECTED_ROOTS", {fs_policy._canonical(keys)})  # noqa: SLF001
    canon = str(fs_policy._canonical(keys))  # noqa: SLF001
    drive, rest = canon[0], canon[3:]
    # An admin share of a drive (any host: this PC's own network address
    # cannot be told from the text) is read as that drive.
    assert fs_policy.is_protected_path(f"\\\\192.0.2.7\\{drive}$\\{rest}\\vault.db") is True
    assert fs_policy.is_protected_path(f"//192.0.2.7/{drive.lower()}$/{rest}") is True
    for host in ("localhost", "kilnpc", "127.0.0.1"):  # this PC's admin share: true words
        spelled = f"\\\\{host}\\{drive}$\\{rest}\\vault.db"
        assert fs_policy.is_protected_path(spelled) is True, spelled
        assert fs_policy.fs_read_ok(spelled) == (
            False, "path is a protected secrets/key directory and is not readable"
        ), spelled
    # Any other share holding the protected folder's last two names in a row.
    assert fs_policy.is_protected_path("\\\\192.0.2.7\\data\\home\\secrets\\vault.db") is True
    assert fs_policy.is_protected_path("\\\\?\\UNC\\192.0.2.7\\data\\HOME\\Secrets") is True
    assert fs_policy.is_protected_path("\\\\192.0.2.7\\data\\home\\other\\a.txt") is False
    assert fs_policy.is_protected_path(f"\\\\192.0.2.7\\{drive}$\\elsewhere\\a.txt") is False
    # ``..`` is folded by text, never climbing past the share.
    assert fs_policy.is_protected_path("\\\\192.0.2.7\\data\\home\\x\\..\\secrets\\a") is True
    assert opened == [], opened


def test_canonical_folds_a_share_by_text(opened: list[str]) -> None:
    for spelled in ("\\\\?\\UNC\\evil-host\\share\\a\\..\\b", "//evil-host/share/a/../b", "\\\\.\\UNC\\evil-host\\share\\b"):
        assert str(fs_policy._canonical(spelled)) == "\\\\evil-host\\share\\b", spelled  # noqa: SLF001
    assert opened == [], opened


# -- 3. a share listed as a folder Jarvis may read still reads what is in it ---

INSIDE = ["\\\\nas\\clients\\a.pdf", "//nas/clients/sub/b.pdf", "\\\\NAS\\Clients\\c.pdf",
          "\\\\?\\UNC\\nas\\clients\\d.pdf", "\\\\nas\\clients"]
OUTSIDE = ["\\\\nas\\other\\a.pdf", "\\\\nas\\clients-old\\a.pdf", "\\\\nas2\\clients\\a.pdf",
]


class _Cfg:
    def __init__(self, folders: list[str], home: Path) -> None:
        self.readable_folders = folders
        self.home = home
        self.chat_files_dir = home / "chat files"


@pytest.mark.parametrize("share", ["\\\\nas\\clients", "//nas/clients/", "\\\\nas\\clients\\", "\\\\?\\UNC\\nas\\clients"])
def test_a_share_root_holds_its_files_in_every_limit(
    opened: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, share: str
) -> None:
    # A refusal's hint (``same_name_inside``) looks for the refused path's
    # last NAMES inside the user's OWN listed folder: a share the user chose,
    # never the host the refused text names. Recorded, then left out here.
    hinted: list[str] = []
    monkeypatch.setattr(fs_policy, "same_name_inside", lambda p: hinted.append(str(p)) or "")
    cfg = _Cfg([share], tmp_path / "home")
    fs_policy.use_config(cfg)
    try:
        for path in INSIDE:
            assert fs_policy.fs_read_ok(path) == (True, ""), (share, path)
        for path in OUTSIDE:
            assert fs_policy.fs_read_ok(path)[0] is False, (share, path)
    finally:
        fs_policy.use_config(None)
    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", share)
    for path in INSIDE:
        assert fs_policy.fs_read_ok(path) == (True, ""), (share, path)
    for path in OUTSIDE:
        assert fs_policy.fs_read_ok(path) == (False, fs_policy.READ_REFUSAL_INSTALL), (share, path)
    monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST")
    token = fs_policy.confine_reads([share])
    try:
        for path in INSIDE:
            assert fs_policy.fs_path_allowed(path), (share, path)
        for path in OUTSIDE:
            assert not fs_policy.fs_path_allowed(path), (share, path)
    finally:
        fs_policy.release_reads(token)
    assert opened == [], opened


def test_a_mapped_drive_root_that_resolves_to_a_share_holds_its_files(
    opened: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Z:\ is the user's own mapping of \\nas\clients: resolve() answers the
    # share (stood in here: nothing is opened), with its trailing separator.
    trapped = Path.resolve

    def resolve(self: Path, *a: Any, **k: Any) -> Path:
        text = str(self)
        if text[:2].upper() == "Z:":
            return Path("\\\\nas\\clients\\" + text[3:])
        return trapped(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert str(Path("Z:\\").resolve()) == "\\\\nas\\clients\\"
    cfg = _Cfg(["Z:\\"], tmp_path / "home")  # held: the policy keeps it weakly
    fs_policy.use_config(cfg)
    try:
        for path in ("Z:\\a.pdf", "Z:\\sub\\b.pdf", "\\\\nas\\clients\\c.pdf"):
            assert fs_policy.fs_read_ok(path) == (True, ""), path
        assert fs_policy.fs_read_ok("\\\\nas\\other\\a.pdf")[0] is False
    finally:
        fs_policy.use_config(None)
    assert opened == [], opened


def test_a_drive_root_holds_its_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drive = Path(tmp_path.anchor)  # C:\ — written with its trailing separator
    assert fs_policy._within(fs_policy._canonical(tmp_path / "a.txt"), fs_policy._canonical(drive))  # noqa: SLF001
    assert fs_policy._within(fs_policy._canonical(drive), fs_policy._canonical(drive))  # noqa: SLF001


# -- 4. file_search: a root inside the session's own share workspace ---------


class _Stub(FileSearchService):
    def __init__(self) -> None:
        super().__init__([])
        self.calls: list[Any] = []

    def search(self, query: str, **kw: Any) -> list[dict]:  # type: ignore[override]
        self.calls.append([str(r) for r in kw.get("roots") or []])
        return []


@pytest.mark.parametrize("root", ["\\\\server\\share\\clients\\2025", "//server/share/clients/2025",
                                  "\\\\server\\share\\clients"])
async def test_file_search_may_search_inside_its_own_share_workspace(opened: list[str], root: str) -> None:
    svc = _Stub()
    ctx = ToolContext(workspace=Path("\\\\server\\share\\clients"), session_id="s1", agent_run_id="r1",
                      config=None, event_bus=EventBus(), engine=None)
    res = await FileSearchTool(svc).execute({"query": "x", "root": root}, ctx)
    assert res.ok, res.error
    assert len(svc.calls) == 1
    assert opened == [], opened


@pytest.mark.parametrize("root", ["\\\\server\\share\\other", "\\\\server\\share\\clients\\..\\other",
                                  "\\\\evil-host\\share\\clients"])
async def test_file_search_refuses_a_share_outside_its_own_share_workspace(opened: list[str], root: str) -> None:
    svc = _Stub()
    ctx = ToolContext(workspace=Path("\\\\server\\share\\clients"), session_id="s1", agent_run_id="r1",
                      config=None, event_bus=EventBus(), engine=None)
    res = await FileSearchTool(svc).execute({"query": "x", "root": root}, ctx)
    assert res.ok is False and "another computer" in (res.error or "")
    assert svc.calls == [] and opened == []
