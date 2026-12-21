"""The desktop child (next leaps 35-a): reads OTHER programs' windows on this PC.

``desktop/client`` starts this module as a short-lived process
(``ironjarvis.exe desktop-worker``), hands it ONE JSON request on stdin, reads
ONE JSON answer from stdout and kills it at its deadline. Windows UI
Automation is COM, and a call into another program's window can wait inside
Windows for as long as that program is stuck; nothing that can wait inside
Windows runs in the daemon (the v1.410.2 rule).

WHAT IT NEVER DOES. It never presses, types, selects, scrolls, focuses or
moves anything, and never brings a window to the front: it only READS (no
``Invoke``, ``SetValue``, ``SetFocus``, ``Select``, ``SendInput``,
``SetForegroundWindow``, ``PostMessage``; pinned by
``tests/test_leap35a_worker_pin.py``). It never reads a window on the never
list (``desktop/never.py``), checked again here on the window itself, and
never reads the value of a password field or of a field whose name reads as a
password, a card, a bank account or a one-time code.

REQUESTS (``{"op": ...}``):

* ``ready``    the UI Automation library loads (the ``doctor`` check). Reads
               no window.
* ``windows``  the top-level windows on screen: id, title, window class,
               program file, the program's own name and publisher, and where
               the window is. No window's contents.
* ``look``     ``{window, pid, path, depth, never}``: the window's controls,
               depth first (role, name, value, enabled, password, a stable id
               from Windows' runtime id; 35-b: the program's own id for the
               control and where it is on screen, for acting and its pointer),
               at most :data:`MAX_NODES`. Refused
               when the window now belongs to another program or is on the
               never list.
* ``picture``  ``{window, pid, path, never}``: the window as a PNG (``PrintWindow``),
               under the same checks.

The UI Automation library's Python code is made at BUILD time into the
packaged app (``packaging/ironjarvis.spec``); a packaged app that lacks it
answers ``no_library``, never makes it at run time. A development run makes
it once, into its own environment.

Every answer is ``{"ok": bool, ...}``; a refusal carries ``error`` (one plain
sentence) and ``code``.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import threading
import time
from typing import Any, Callable, Iterable

#: Exit after this long with no request (warm worker idle timeout).
IDLE_S = 120.0
_UIA_LOCAL = threading.local()

#: The most controls one look returns, and the deepest it goes.
MAX_NODES = 400
DEPTH_DEFAULT, DEPTH_MAX = 12, 30
#: The most characters of one control's name and of its value.
NAME_CHARS, VALUE_CHARS = 200, 2000
#: The most windows ``windows`` lists.
MAX_WINDOWS = 200
#: A picture is scaled down to at most this many pixels wide.
PICTURE_MAX_W = 1600
NOT_READ = "(not read)"

#: UI Automation control types (UIA_ButtonControlTypeId = 50000 and on).
ROLES = (
    "button", "calendar", "check box", "combo box", "edit", "link", "image", "list item", "list",
    "menu", "menu bar", "menu item", "progress bar", "radio button", "scroll bar", "slider", "spinner",
    "status bar", "tab", "tab item", "text", "tool bar", "tool tip", "tree", "tree item", "custom",
    "group", "thumb", "data grid", "data item", "document", "split button", "window", "pane",
    "header", "header item", "table", "title bar", "separator", "semantic zoom", "app bar",
)
#: Roles whose text is read through the text pattern when they have no value.
_TEXT_ROLES = frozenset({"document", "edit"})
#: Roles that hold a field (35-a review round 2): what is inside one whose
#: name reads as private is not read either, and a child's name is read with
#: its holder's ("Card" + "Number"). Never a window, pane or document: their
#: names are titles ("passwords.txt - Notepad"), not a field's label.
FIELD_HOLDERS = frozenset({"group", "combo box", "edit", "custom", "spinner", "data item", "list item"})


def role_name(control_type: Any) -> str:
    try:
        i = int(control_type) - 50000
    except (TypeError, ValueError):
        return "control"
    return ROLES[i] if 0 <= i < len(ROLES) else "control"


def _clip(text: Any, n: int) -> str:
    s = str(text or "").replace("\x00", "")
    return s if len(s) <= n else s[: n - 1] + "…"


def refuse(code: str, error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": error, **extra}


# ------------------------------------------------------------- Windows (ctypes) --


def _user32() -> Any:
    import ctypes  # noqa: PLC0415

    return ctypes.windll.user32  # type: ignore[attr-defined]


def _exe_path(pid: int) -> str:
    """The program file of process ``pid`` ("" when it cannot be looked into,
    such as a program running as administrator)."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value
    finally:
        k32.CloseHandle(handle)


_VERSION: dict[str, tuple[str, str]] = {}


def _version_strings(path: str) -> tuple[str, str]:
    """``(own name, publisher)`` from the program file's version resource:
    its FileDescription (else ProductName) and CompanyName. Cached per
    path; ("", "") when it has none."""
    if not path:
        return "", ""
    if path in _VERSION:
        return _VERSION[path]
    out = ("", "")
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        ver = ctypes.windll.version  # type: ignore[attr-defined]
        size = ver.GetFileVersionInfoSizeW(path, None)
        if size:
            data = ctypes.create_string_buffer(size)
            if ver.GetFileVersionInfoW(path, 0, size, data):
                ptr = ctypes.c_void_p()
                length = wintypes.UINT()
                langs: list[str] = []
                if ver.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(length)) and length.value >= 4:
                    arr = ctypes.cast(ptr, ctypes.POINTER(wintypes.WORD * (length.value // 2))).contents
                    for i in range(0, len(arr) - 1, 2):
                        langs.append(f"{arr[i]:04x}{arr[i + 1]:04x}")
                langs += ["040904b0", "040904e4", "000004b0"]

                def query(key: str) -> str:
                    for lang in langs:
                        p = ctypes.c_wchar_p()
                        n = wintypes.UINT()
                        if ver.VerQueryValueW(data, f"\\StringFileInfo\\{lang}\\{key}", ctypes.byref(p), ctypes.byref(n)) and n.value:
                            return str(p.value or "").strip()
                    return ""

                out = (query("FileDescription") or query("ProductName"), query("CompanyName"))
    except Exception:  # noqa: BLE001 — a program with no version resource is named by its file
        out = ("", "")
    _VERSION[path] = out
    return out


def _window_facts(hwnd: int) -> dict[str, Any] | None:
    """What a top-level window is (no contents). None when it is gone."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    u = _user32()
    if not u.IsWindow(hwnd):
        return None
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title_len = u.GetWindowTextLengthW(hwnd)
    tbuf = ctypes.create_unicode_buffer(min(int(title_len), 1000) + 1)
    u.GetWindowTextW(hwnd, tbuf, len(tbuf))
    cbuf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, cbuf, 256)
    rect = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(rect))
    real_pid = int(pid.value)
    path = _exe_path(real_pid)
    unresolved = False
    from iron_jarvis.desktop.never import FRAME_HOSTS, exe_of  # noqa: PLC0415

    if exe_of(path) in FRAME_HOSTS:
        # A Store app's frame: the program is the one that owns its content.
        found = _frame_owner(hwnd, real_pid)
        if found:
            real_pid = found
            path = _exe_path(found)
        else:
            unresolved = True
    product, publisher = _version_strings(path)
    return {
        "id": f"w{int(hwnd)}",
        "hwnd": int(hwnd),
        "pid": real_pid,
        "path": path,
        "title": _clip(tbuf.value, 300),
        "cls": cbuf.value,
        "product": _clip(product, 200),
        "publisher": _clip(publisher, 200),
        "unresolved": unresolved,
        "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
        "minimized": bool(u.IsIconic(hwnd)),
    }


def _frame_owner(hwnd: int, host_pid: int) -> int:
    """The process that owns a frame host's content window, or 0."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    u = _user32()
    found = [0]
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(child: int, _l: int) -> bool:
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(child, ctypes.byref(p))
        if p.value and int(p.value) != int(host_pid):
            found[0] = int(p.value)
            return False
        return True

    u.EnumChildWindows(hwnd, proc_type(each), 0)
    return found[0]


def _cloaked(hwnd: int) -> bool:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    try:
        val = wintypes.DWORD()
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(  # type: ignore[attr-defined]
            wintypes.HWND(hwnd), 14, ctypes.byref(val), ctypes.sizeof(val)
        )
        return hr == 0 and val.value != 0
    except Exception:  # noqa: BLE001
        return False


def op_windows(_req: dict) -> dict[str, Any]:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    u = _user32()
    handles: list[int] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd: int, _l: int) -> bool:
        if len(handles) >= MAX_WINDOWS * 3:
            return False
        if not u.IsWindowVisible(hwnd) or u.GetWindowTextLengthW(hwnd) <= 0:
            return True
        if u.GetWindow(hwnd, 4):  # GW_OWNER: an owned pop-up, not a program's window
            return True
        ex = u.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        if ex & 0x00000080:  # WS_EX_TOOLWINDOW
            return True
        if _cloaked(hwnd):
            return True
        handles.append(int(hwnd))
        return True

    u.EnumWindows(proc_type(each), 0)
    out = []
    for h in handles:
        facts = _window_facts(h)
        if facts is not None:
            out.append(facts)
        if len(out) >= MAX_WINDOWS:
            break
    return {"ok": True, "windows": out}


def _checked(req: dict) -> "tuple[dict[str, Any] | None, dict[str, Any] | None]":
    """``(facts, None)`` for the window the request names when it still
    belongs to the program the daemon checked and is not on the never list;
    ``(None, refusal)`` otherwise."""
    from iron_jarvis.desktop.never import never_hit  # noqa: PLC0415

    try:
        hwnd = int(str(req.get("window") or "").lstrip("w"))
    except ValueError:
        return None, refuse("bad_window", "That is not a window id from the list of open windows.")
    facts = _window_facts(hwnd)
    if facts is None:
        return None, refuse("gone", "That window is closed now.")
    if int(req.get("pid") or 0) != int(facts["pid"]) or str(req.get("path") or "").casefold() != str(facts["path"]).casefold():
        return None, refuse("changed", "That window now belongs to another program. Nothing was read.")
    hit = never_hit(facts, req.get("never") or (), req.get("own_pids") or ())
    if hit is not None:
        return None, refuse("never", hit.refusal(), never=hit.key)
    return facts, None


# ------------------------------------------------------------- UI Automation --


def _uia() -> Any:
    """The UI Automation client module (made at build time in the packaged
    app; a development run makes it once)."""
    try:
        from comtypes.gen import UIAutomationClient as UIA  # noqa: PLC0415
    except ImportError:
        if getattr(sys, "frozen", False):
            raise
        import comtypes.client  # noqa: PLC0415

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA  # noqa: PLC0415
    return UIA


def _automation() -> "tuple[Any, Any]":
    # Importing comtypes starts COM on this thread itself (single-threaded on
    # the reading worker's main thread; MTA on desktop_act_worker's action
    # thread). Caching per-thread keeps each apartment isolated while reusing
    # the COM client across warm requests.
    cached = getattr(_UIA_LOCAL, "pair", None)
    if cached is not None:
        return cached
    import comtypes.client  # noqa: PLC0415

    UIA = _uia()
    pair = (UIA, comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation))
    _UIA_LOCAL.pair = pair
    return pair


def op_ready(_req: dict) -> dict[str, Any]:
    try:
        _automation()
    except Exception as exc:  # noqa: BLE001
        return refuse("no_library", f"Reading program windows is not available on this install ({type(exc).__name__}).")
    return {"ok": True}


def _value_of(el: Any, UIA: Any, role: str) -> str | None:
    """A control's text, ``""`` for none, or ``None`` when reading it FAILED
    (H-33, 35-c's validator: a box whose text could not be read was taken as
    empty, so a recorded task's typing step typed over it). UI Automation
    answers an unsupported property with its empty default; only a call
    that raises is a failed read."""
    failed = False
    try:
        v = el.GetCurrentPropertyValue(UIA.UIA_ValueValuePropertyId)
    except Exception:  # noqa: BLE001
        v, failed = None, True
    if isinstance(v, str) and v:
        return _clip(v, VALUE_CHARS)
    if role in _TEXT_ROLES:
        try:
            pat = el.GetCurrentPattern(UIA.UIA_TextPatternId)
            if pat:
                text = pat.QueryInterface(UIA.IUIAutomationTextPattern).DocumentRange.GetText(VALUE_CHARS + 1)
                return _clip(text, VALUE_CHARS)
        except Exception:  # noqa: BLE001
            return None
    return None if failed else ""


def _runtime_id(el: Any) -> str:
    try:
        rid = el.GetRuntimeId()
        return ".".join(str(int(x)) for x in rid) if rid else ""
    except Exception:  # noqa: BLE001
        return ""


def rect_of(el: Any) -> "list[int] | None":
    """Where a control is on screen (physical pixels), or None. A read."""
    try:
        r = el.CurrentBoundingRectangle
        box = [int(r.left), int(r.top), int(r.right), int(r.bottom)]
    except Exception:  # noqa: BLE001
        return None
    return box if box[2] > box[0] and box[3] > box[1] else None


def _window_pid(hwnd: int) -> int:
    """The process that made the window (a Store app's frame host for one)."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    pid = wintypes.DWORD()
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _part_refused(pid: int, el: Any, req: dict, seen: dict[int, bool]) -> bool:
    """A part of the window drawn by ANOTHER process (a sign-in prompt one
    program raises over its own window, a password manager's fill box): is
    that program on the never list? Checked once per process; a process
    whose program cannot be told is refused (the safe side). 35-a review."""
    if pid in seen:
        return seen[pid]
    from iron_jarvis.desktop.never import never_hit  # noqa: PLC0415

    try:
        path = _exe_path(pid)
        product, publisher = _version_strings(path) if path else ("", "")
        try:
            cls = str(el.CurrentClassName or "")
            title = str(el.CurrentName or "")
        except Exception:  # noqa: BLE001
            cls, title = "", ""
        facts = {"pid": pid, "path": path, "product": product, "publisher": publisher, "cls": cls,
                 "title": title, "unresolved": not path}
        refused = never_hit(facts, req.get("never") or (), req.get("own_pids") or ()) is not None
    except Exception:  # noqa: BLE001 — a check that fails is a refusal
        refused = True
    seen[pid] = refused
    return refused


#: What a part of the window drawn by a program on the never list reads as.
OTHER_PART = "(part of another program, not read)"


def op_look(req: dict) -> dict[str, Any]:
    from iron_jarvis.desktop.never import sensitive_field  # noqa: PLC0415

    facts, refusal = _checked(req)
    if refusal is not None:
        return refusal
    assert facts is not None
    try:
        depth_max = max(1, min(int(req.get("depth") or DEPTH_DEFAULT), DEPTH_MAX))
    except (TypeError, ValueError):
        depth_max = DEPTH_DEFAULT
    try:
        UIA, uia = _automation()
    except Exception as exc:  # noqa: BLE001
        return refuse("no_library", f"Reading program windows is not available on this install ({type(exc).__name__}).")
    try:
        root = uia.ElementFromHandle(int(facts["hwnd"]))
        walker = uia.ControlViewWalker
    except Exception:  # noqa: BLE001
        return refuse("no_controls", "This program does not show its controls to Windows, so it cannot be read this way.")
    nodes: list[dict[str, Any]] = []
    truncated = False
    hidden_values = 0
    # The window's own processes: the program checked, and the one that made
    # the window (a Store app's frame host). Any other process's part is
    # checked against the never list before it is read.
    try:
        ours = {int(facts["pid"]), _window_pid(int(facts["hwnd"]))}
    except Exception:  # noqa: BLE001
        ours = {int(facts["pid"])}
    others: dict[int, bool] = {}
    # Each entry: the element, its depth, whether a field around it reads as
    # private (its value is then not read either: an unnamed box inside a
    # box named "Account number"), its parent's name (a field named just
    # "Number" inside a group named "Card" reads as "Card Number"), and its
    # parent's place in ``nodes``.
    stack: list[tuple[Any, int, bool, str, int]] = [(root, 0, False, "", -1)]

    def _cut(at: int) -> None:
        # 35-b review round 5: the controls under ``nodes[at]`` were not all
        # read. ``desktop/dialogs`` refuses in a dialog box cut before its
        # file name box; never shown to the model (``render``).
        if 0 <= at < len(nodes):
            nodes[at]["cut"] = True

    while stack:
        el, depth, inside_private, parent_name, parent = stack.pop()
        if len(nodes) >= MAX_NODES:
            truncated = True
            # The control not read sits inside every dialog box whose
            # controls were not all read, and so does its parent.
            _cut(parent)
            break
        try:
            pid = int(el.CurrentProcessId or 0)
        except Exception:  # noqa: BLE001 — a control that went away
            _cut(parent)
            continue
        if pid and pid not in ours and _part_refused(pid, el, req, others):
            # Never read: no name, no value, nothing under it.
            nodes.append({"depth": depth, "role": "other", "name": OTHER_PART, "id": "", "cut": True})
            continue
        try:
            role = role_name(el.CurrentControlType)
            name = _clip(el.CurrentName, NAME_CHARS)
            auto_id = _clip(el.CurrentAutomationId, NAME_CHARS)
            is_password = bool(el.CurrentIsPassword)
            enabled = bool(el.CurrentIsEnabled)
        except Exception:  # noqa: BLE001 — a control that went away
            _cut(parent)
            continue
        node: dict[str, Any] = {"depth": depth, "role": role, "name": name, "enabled": enabled,
                                "id": _runtime_id(el)}
        # 35-b: the program's own id for the control (a file dialog's name
        # box is "1001", its commit button "1") and where it is on screen
        # (the acting pointer). Never shown to the model (``render``).
        if auto_id:
            node["aid"] = auto_id[:60]
        if role == "window" and depth > 0:
            # 35-b: the class of a window INSIDE the one read (a program's
            # owned Save dialog is a "#32770" dialog box): the daemon finds a
            # file dialog by it (``desktop/dialogs.dialogs``), as the acting
            # child does. Never shown to the model (``render``).
            try:
                node["cls"] = _clip(el.CurrentClassName, 60)
            except Exception:  # noqa: BLE001 — a window that went away
                # A dialog box or not, it cannot tell: ``desktop/dialogs``
                # refuses everything in it (35-b review round 7).
                node["cls"] = ""
                node["may_be_dialog"] = True
        box = rect_of(el)
        if box is not None:
            node["rect"] = box
        # The password flag is honoured in ONE place, sensitive_field (a
        # second copy here would be a guard no test can reach: 35-a review
        # round 5). Its own test is an unnamed password box.
        private = (
            inside_private
            or sensitive_field(name, auto_id, is_password)
            or (bool(parent_name) and bool(name) and sensitive_field(f"{parent_name} {name}"))
        )
        if private:
            # NEVER READ: the value is not asked for at all.
            node["password"] = bool(is_password)
            node["value"] = NOT_READ
            hidden_values += 1
        else:
            value = _value_of(el, UIA, role)
            if value is None:
                # H-33: never taken as empty (``desktop/replay.box_check``).
                node["unread"] = True
            elif value and value != name:
                node["value"] = value
        nodes.append(node)
        here = len(nodes) - 1
        holder = role in FIELD_HOLDERS
        children: list[Any] = []
        try:
            child = walker.GetFirstChildElement(el)
            if child and depth + 1 > depth_max:
                _cut(here)  # deeper than the depth asked: not read
                child = None
            # More than MAX_NODES under one control always ends in the stop
            # at MAX_NODES above, which marks it.
            while child and len(children) < MAX_NODES:
                children.append(child)
                child = walker.GetNextSiblingElement(child)
        except Exception:  # noqa: BLE001 — what is under it was not all read
            _cut(here)
        for child in reversed(children):
            stack.append((child, depth + 1, inside_private or (private and holder), name if holder else "", here))
    if not nodes or (len(nodes) == 1 and not nodes[0].get("name")):
        return refuse("no_controls", "This program does not show its controls to Windows, so it cannot be read this way.")
    return {"ok": True, "window": {k: facts[k] for k in ("id", "title", "product", "rect")},
            "nodes": nodes, "truncated": truncated, "hidden_values": hidden_values}


def op_picture(req: dict) -> dict[str, Any]:
    facts, refusal = _checked(req)
    if refusal is not None:
        return refusal
    assert facts is not None
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    u = _user32()
    g = ctypes.windll.gdi32  # type: ignore[attr-defined]
    left, top, right, bottom = facts["rect"]
    w, h = max(1, right - left), max(1, bottom - top)
    if facts.get("minimized") or w * h > 40_000_000:
        return refuse("no_picture", "That window is minimized, so there is no picture of it.")
    hdc_screen = u.GetDC(0)
    hdc = g.CreateCompatibleDC(hdc_screen)
    bmp = g.CreateCompatibleBitmap(hdc_screen, w, h)
    old = g.SelectObject(hdc, bmp)
    try:
        if not u.PrintWindow(wintypes.HWND(int(facts["hwnd"])), hdc, 2):  # PW_RENDERFULLCONTENT
            return refuse("no_picture", "Windows could not draw that window.")

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]

        info = BITMAPINFOHEADER()
        info.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.biWidth, info.biHeight, info.biPlanes, info.biBitCount = w, -h, 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        if not g.GetDIBits(hdc, bmp, 0, h, buf, ctypes.byref(info), 0):
            return refuse("no_picture", "Windows could not draw that window.")
        from PIL import Image  # noqa: PLC0415

        img = Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
        if w > PICTURE_MAX_W:
            img = img.resize((PICTURE_MAX_W, max(1, int(h * PICTURE_MAX_W / w))))
        out = io.BytesIO()
        img.save(out, format="PNG")
    finally:
        g.SelectObject(hdc, old)
        g.DeleteObject(bmp)
        g.DeleteDC(hdc)
        u.ReleaseDC(0, hdc_screen)
    return {"ok": True, "png": base64.b64encode(out.getvalue()).decode("ascii"),
            "window": {k: facts[k] for k in ("id", "title", "product", "rect")}}


OPS = {"ready": op_ready, "windows": op_windows, "look": op_look, "picture": op_picture}


def handle(req: Any) -> dict[str, Any]:
    if isinstance(req, dict) and req.get("op") == "ping":
        return {"ok": True, "pid": os.getpid()}
    if sys.platform != "win32":
        return refuse("not_windows", "Reading program windows needs Windows.")
    if not isinstance(req, dict):
        return refuse("bad_request", "The request was not understood.")
    op = OPS.get(str(req.get("op") or ""))
    if op is None:
        return refuse("bad_request", "The request was not understood.")
    try:
        return op(req)
    except Exception as exc:  # noqa: BLE001 — one sentence, never a traceback
        return refuse("failed", f"Reading the window failed ({type(exc).__name__}).")


#: DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2.
PER_MONITOR_AWARE_V2 = -4


def dpi_aware() -> bool:
    """Make this child per-monitor DPI aware, BEFORE any window call, so
    ``GetWindowRect`` gives physical screen pixels (the reading border's
    ``screen.screenToDipRect`` in ``desktop/main.js`` expects them). A
    DPI-unaware process gets rects scaled to 96 DPI: at 150% the border would
    cover two thirds of the window, shifted to the top left. Falls back to
    ``SetProcessDPIAware`` (system aware) on an older Windows. Changes only
    this short-lived child. True when one of them took."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes  # noqa: PLC0415

        u = ctypes.windll.user32  # type: ignore[attr-defined]
        try:
            fn = u.SetProcessDpiAwarenessContext
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_int
            if fn(ctypes.c_void_p(PER_MONITOR_AWARE_V2)):
                return True
        except (AttributeError, OSError):
            pass
        return bool(u.SetProcessDPIAware())
    except Exception:  # noqa: BLE001 — a border slightly off beats no answer
        return False


def serve(
    lines: Iterable[str],
    write: Callable[[str], None],
    *,
    idle_s: float = IDLE_S,
    on_idle: "Callable[[], None] | None" = None,
) -> str:
    """Line-by-line JSON loop (same no-stdin-thread watchdog pattern as
    ``tts_worker.serve``). Works for both warm persistent sessions and
    one-shot EOF callers. Returns ``"eof"`` or ``"idle"``."""
    lock = threading.Lock()
    state = {"busy": False, "last": time.monotonic(), "idle": False}
    done = threading.Event()

    def _watch() -> None:
        while not done.is_set():
            with lock:
                left = idle_s - (time.monotonic() - state["last"])
                fire = not state["busy"] and left <= 0 and not state["idle"]
                if fire:
                    state["idle"] = True
            if fire:
                if on_idle is not None:
                    on_idle()
                return
            done.wait(min(max(left, 0.05), 1.0))

    threading.Thread(target=_watch, name="desktop-idle", daemon=True).start()
    try:
        for line in lines:
            with lock:
                if state["idle"]:
                    break
                state["busy"] = True
            try:
                text = line.strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except Exception:  # noqa: BLE001
                    req = None
                write(json.dumps(handle(req), ensure_ascii=False))
            finally:
                with lock:
                    state["busy"] = False
                    state["last"] = time.monotonic()
    finally:
        done.set()
    with lock:
        return "idle" if state["idle"] else "eof"


def _idle_limit() -> float:
    raw = os.environ.get("IRONJARVIS_WORKER_IDLE_S")
    if raw:
        try:
            v = float(raw)
            if v > 0:
                return v
        except ValueError:
            pass
    return IDLE_S


def main() -> int:
    dpi_aware()
    in_buf = getattr(sys.stdin, "buffer", None)
    out_buf = getattr(sys.stdout, "buffer", None)
    lines: Iterable[str] = (
        (raw.decode("utf-8", errors="replace") for raw in iter(in_buf.readline, b""))
        if in_buf is not None
        else sys.stdin
    )

    def _write(text: str) -> None:
        if out_buf is not None:
            out_buf.write((text + "\n").encode("utf-8"))
            out_buf.flush()
        else:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()

    def _idle() -> None:
        try:
            if out_buf is not None:
                out_buf.flush()
            else:
                sys.stdout.flush()
        finally:
            os._exit(0)

    serve(lines, _write, idle_s=_idle_limit(), on_idle=_idle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
