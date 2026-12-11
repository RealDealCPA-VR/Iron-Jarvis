"""A page host for the Jarvis browser's tests (next leaps 07-a).

It stands in for ``browser/managed_backend.EdgePageHost`` (Edge through
Playwright) and ONLY for that: ``ManagedBackend``, the ``BrowserRuntime``,
the browser tools, the risk door, the approvals and the registry above it are
the shipped code. Pages answer the page reader's six operations in the shape
the add-on's ``content/index.ts`` (and ``content/managed.ts``) answer them.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any


from .browser_peer import FakeElement

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000b49444154789c63f80f0400000301010036ed0d750000000049454e44ae426082"
)
JPEG_MARK = b"\xff\xd8\xff\xe0fake-jpeg"


@dataclass
class FakePage:
    url: str = "about:blank"
    title: str = ""
    text: str = ""
    elements: list[dict[str, Any]] = field(default_factory=list)
    version: int = 1
    scrolled: str = "top"


class FakePageHost:
    """``EdgePageHost``'s surface, in memory. ``sites`` maps an address to
    ``(title, text, elements)`` for :meth:`goto`."""

    def __init__(self, sites: dict[str, tuple[str, str, list[dict[str, Any]]]] | None = None) -> None:
        self.sites = dict(sites or {})
        self.started = 0
        self.closed = 0
        self.killed = 0
        self.calls: list[tuple[str, Any]] = []
        self.cleared: list[str] = []
        self.screenshots = 0
        self._pages: list[FakePage] = []
        self._alive = False
        self._snap = 0
        #: 07-b: clicking the element with this id opens this address (a
        #: button that leads to the next page of a recorded task).
        self.click_goes: dict[str, str] = {}
        #: 07-c: a window the person sees (recording a task).
        self.visible = False
        #: 07-c: the recorder: each page's binding sink, the steps with no
        #: binding (taken by ``record_take``), and the recorder's idle stop.
        self._record_sinks: dict[int, Any] = {}
        self._record_queue: list[dict[str, Any]] = []
        self.record_idle = False

    # -- life --------------------------------------------------------------
    async def start(self) -> None:
        self.started += 1
        self._alive = True

    async def close(self) -> None:
        self.closed += 1
        self._alive = False

    def kill(self) -> list[int]:
        self.killed += 1
        self._alive = False
        return []

    def pids(self) -> list[int]:
        return []

    def alive(self) -> bool:
        return self._alive

    # -- pages -------------------------------------------------------------
    def pages(self) -> list[FakePage]:
        return list(self._pages)

    async def new_page(self) -> FakePage:
        page = FakePage()
        self._pages.append(page)
        return page

    async def close_page(self, page: FakePage) -> None:
        self._pages.remove(page)

    async def bring_to_front(self, page: FakePage) -> None:
        self.calls.append(("bring_to_front", page.url))

    def page_url(self, page: FakePage) -> str:
        return page.url

    async def page_title(self, page: FakePage) -> str:
        return page.title

    async def goto(self, page: FakePage, url: str, timeout_s: float) -> None:
        self.calls.append(("goto", url))
        title, text, elements = self.sites.get(url, (f"Page at {url}", "", []))
        page.url, page.title, page.text = url, title, text
        page.elements = [dict(e) for e in elements]
        page.version += 1

    async def screenshot(self, page: FakePage, *, jpeg: bool = False) -> bytes:
        self.screenshots += 1
        self.calls.append(("screenshot", jpeg))
        return JPEG_MARK if jpeg else PNG_1X1

    async def clear_site(self, host: str) -> None:
        self.cleared.append(host)

    # -- 07-c: the recorder (``EdgePageHost.record_pump`` / ``record_stop``) --
    async def record_pump(self, page: FakePage, on_step: Any) -> dict[str, Any]:
        self.calls.append(("record_pump", page.url))
        self._record_sinks[id(page)] = on_step
        taken, self._record_queue = self._record_queue, []
        return {"steps": taken, "url": page.url, "idle": self.record_idle}

    async def record_stop(self, page: FakePage) -> list[dict[str, Any]]:
        self.calls.append(("record_stop", page.url))
        taken, self._record_queue = self._record_queue, []
        return taken

    def person(self, step: dict[str, Any], *, binding: bool = True, page: "FakePage | None" = None) -> None:
        """The person takes ``step`` in the recording window: sent through the
        binding as it happens (or, with ``binding`` False, kept for the next
        ``record_take``), with the page it was taken on."""
        import json as _json

        page = page or self._pages[0]
        sent = {"step": step, "url": page.url}
        sink = self._record_sinks.get(id(page))
        if binding and sink is not None:
            sink(_json.dumps(sent))
        else:
            self._record_queue.append(sent)

    def person_goes(self, url: str, page: "FakePage | None" = None) -> None:
        """The window moves to ``url`` (an address typed, or a click's result)."""
        page = page or self._pages[0]
        title, text, elements = self.sites.get(url, (f"Page at {url}", "", []))
        page.url, page.title, page.text = url, title, text
        page.elements = [dict(e) for e in elements]
        page.version += 1

    # -- the page reader ---------------------------------------------------
    def _element(self, page: FakePage, params: dict[str, Any]) -> dict[str, Any]:
        target = params.get("target") or {}
        target = target if isinstance(target, dict) else {}
        wanted = str(target.get("element_id") or "")
        css = str(target.get("css") or "")
        role, name = str(target.get("role") or ""), str(target.get("name") or "")
        for row in page.elements:
            if (wanted and row.get("id") == wanted) or (css and row.get("css") == css):
                return row
            if not wanted and not css and name and row.get("name") == name and row.get("role") == role:
                return row
        raise AssertionError(f"no element {wanted or css or name!r} on {page.url}")

    async def page_call(self, page: FakePage, op: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((op, dict(params)))
        if op == "read_page":
            self._snap += 1
            mode = str(params.get("mode") or "interactive")
            return {"ok": True, "result": {
                "snapshot_id": f"snap_{self._snap:08x}",
                "page_version": page.version,
                # content/snapshot.ts: the id it was sent, 0 when none.
                "tab_id": int(params.get("tab_id") or 0),
                "title": page.title,
                "url": page.url,
                "mode": mode,
                "truncated": False,
                "text": page.text,
                "headings": [],
                "elements": [] if mode == "summary" else [dict(e) for e in page.elements],
                "forms": [],
                "links": [],
                "security": None,
            }}
        if op == "get_elements":
            self._snap += 1
            rows = [dict(e) for e in page.elements]
            return {"ok": True, "result": {
                "snapshot_id": f"snap_{self._snap:08x}",
                "page_version": page.version,
                "elements": rows,
                "count": len(rows),
                "truncated": False,
            }}
        if op == "click":
            row = self._element(page, params)
            page.version += 1
            goes = self.click_goes.get(str(row.get("id") or ""))
            if goes:
                await self.goto(page, goes, 5.0)
            return {"ok": True, "result": {
                "clicked": {"element_id": row["id"], "role": row.get("role"), "name": row.get("name")},
                "url": page.url, "page_version": page.version, "navigated": bool(goes),
            }}
        if op == "type_text":
            row = self._element(page, params)
            page.version += 1
            return {"ok": True, "result": {
                "typed_into": {"element_id": row["id"], "role": row.get("role"), "name": row.get("name")},
                "cleared": bool(params.get("clear")), "submitted": bool(params.get("press_enter")),
                "page_version": page.version,
            }}
        if op == "press_key":
            page.version += 1
            return {"ok": True, "result": {
                "key": str(params.get("key") or ""), "page_version": page.version, "navigated": False,
            }}
        if op == "scroll":
            page.scrolled = str(params.get("direction") or "down")
            return {"ok": True, "result": {"scrolled_to": page.scrolled, "page_version": page.version}}
        return {"ok": False, "failure": {"code": "EXTENSION_ERROR", "fmt": {"detail": f"no {op}"}}}


def button(element_id: str, name: str) -> dict[str, Any]:
    return FakeElement(id=element_id, role="button", name=name).snapshot_row()


def textbox(element_id: str, name: str, *, field_type: str = "", autocomplete: str = "") -> dict[str, Any]:
    return FakeElement(
        id=element_id, role="textbox", name=name, field_type=field_type, autocomplete=autocomplete
    ).snapshot_row()


class FakeWindow:
    """The sign-in window's process (``procs.spawn``'s Popen), in memory."""

    def __init__(self) -> None:
        self._gone = threading.Event()

    @property
    def ended(self) -> bool:
        return self._gone.is_set()

    def end(self) -> None:
        self._gone.set()

    def poll(self) -> int | None:
        return 0 if self.ended else None

    def wait(self, timeout: float | None = None) -> int:
        self._gone.wait(timeout)
        return 0


#: The chat-page turn the Jarvis browser's tests call from. The stream lane
#: registers a resolver for each named turn (``core/risk_door.register_turn``);
#: the Jarvis browser is used only from such a turn (07-a review).
CHAT_TURN = "t-07a-chat"


_HERE_TOKENS: dict[str, Any] = {}


def open_chat_turn(resolver: Any, turn_id: str = CHAT_TURN) -> str:
    """Register ``resolver`` as a chat-page turn's, as the stream lane does,
    and mark the work in this context as a chat-page turn's
    (``browser/tools.jarvis_here``, which ``stream_chat_turn`` sets around a
    chat-page turn). Returns the turn id for ``ToolContext.turn_id``;
    :func:`close_chat_turn` after. Call it in the context the tools run in (a
    sync fixture, or the test itself), never in an async fixture's own task."""
    from iron_jarvis.browser.tools import set_jarvis_here
    from iron_jarvis.core import risk_door

    risk_door.register_turn(turn_id, resolver)
    _HERE_TOKENS[turn_id] = set_jarvis_here(True)
    return turn_id


def close_chat_turn(turn_id: str = CHAT_TURN) -> None:
    from iron_jarvis.browser.tools import reset_jarvis_here
    from iron_jarvis.core import risk_door

    risk_door.unregister_turn(turn_id)
    reset_jarvis_here(_HERE_TOKENS.pop(turn_id, None))


def install(backend: Any, host: FakePageHost) -> list[FakeWindow]:
    """Point a real ``ManagedBackend`` at ``host`` and at fake windows.
    Returns the list the windows it opens are appended to."""
    windows: list[FakeWindow] = []

    def _start(edge: str, profile: Any) -> FakeWindow:
        win = FakeWindow()
        windows.append(win)
        return win

    def _end(win: FakeWindow) -> None:
        win.end()

    backend._factory = lambda: host
    backend._edge_finder = lambda: "msedge.exe"
    backend._window_starter = _start
    backend._window_ender = _end
    return windows
