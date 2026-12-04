"""Next leaps 35-a: the thin border on another program's window while Jarvis
reads it (desktop/main.js ``openDesktopOverlay``).

The window exists only while Jarvis reads: it ignores the mouse, never takes
the focus, is not in the taskbar, and closes itself after a bound whatever
happens; only the dashboard may ask for it (sender-checked); its page ships
in the installer.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DESKTOP = REPO / "desktop"


def _read(name: str) -> str:
    return (DESKTOP / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _body(src: str, head: str) -> str:
    start = src.index(head)
    end = src.index("\n}\n", start)
    return src[start:end]


def test_the_border_window_ignores_the_mouse_and_never_takes_the_focus() -> None:
    body = _body(_read("main.js"), "function openDesktopOverlay(payload) {")
    for must in (
        "focusable: false", "skipTaskbar: true", "transparent: true", "frame: false",
        "win.setIgnoreMouseEvents(true);", "win.showInactive()", "reading-border.html",
        "setTimeout(() => closeDesktopOverlay(id), DESKTOP_OVERLAY_MAX_MS)",
        "nodeIntegration: false", "sandbox: true",
    ):
        assert must in body, must
    assert ".show()" not in body and ".focus()" not in body
    assert "DESKTOP_OVERLAY_MAX_MS = 120 * 1000" in _read("main.js")


def test_only_the_dashboard_may_draw_or_take_it_away() -> None:
    src = _read("main.js")
    for channel in ("desktopOverlay:show", "desktopOverlay:hide"):
        m = re.search(r'ipcMain\.handle\("' + channel + r'", \((\w+), \w+\) => \{(.{0,200}?)\n  \}\);', src, re.S)
        assert m, channel
        arg, body = m.group(1), m.group(2)
        assert body.lstrip().startswith(f"if (!isTrustedDashboardSender({arg})) return null;"), channel


def test_the_bounds_refuse_anything_but_a_real_rectangle() -> None:
    body = _body(_read("main.js"), "function desktopOverlayBounds(rect) {")
    assert "Array.isArray(rect) || rect.length !== 4" in body
    assert "every(Number.isFinite)" in body


def test_the_page_ships_and_the_preload_offers_it() -> None:
    files = json.loads(_read("package.json"))["build"]["files"]
    assert "reading-border.html" in files
    page = _read("reading-border.html")
    assert "Content-Security-Policy" in page and "default-src 'none'" in page
    assert "textContent" in page and "innerHTML" not in page
    preload = _read("preload.js")
    assert 'ipcRenderer.invoke("desktopOverlay:show"' in preload
    assert 'ipcRenderer.invoke("desktopOverlay:hide"' in preload
