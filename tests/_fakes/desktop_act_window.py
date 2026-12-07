"""A small program for the 35-b real-window test, started by the test itself.

Run as a separate process (``python desktop_act_window.py <title>``): it opens
one ordinary Windows window WITHOUT taking the front (the person at the PC
keeps typing where they were), with:

* a text box named "Name" holding :data:`BEFORE`;
* a button "Copy" that copies the Name box into the "Result" box;
* a text box "Result";
* a button "Export" that opens the Windows Save dialog and writes the Name
  box's text into the file chosen there, then prints ``saved <path>``.

With ``dialog`` as its second argument it also opens, at once and without
taking the front, a dialog box of its own ("Export report", window class
``#32770``) OWNED by its window, the way a program's Save dialog is: a file
name box (control id 1001) holding :data:`DIALOG_NAME`, "Save" (id 1: it
writes the Name box's text into the file the name box names), "Cancel" (id 2)
and "New folder" (id 3: it leaves :data:`NEW_FOLDER_MARK` in its working
folder). Windows does not list an owned window as a program's window, so
Jarvis reaches it only inside a look at the program's window (35-b review).
With ``drawn`` instead, the same dialog is of the program's own window class
(:data:`DRAWN_CLASS`), the way a program that draws its own Save dialog has
it (35-b review round 3).

It prints ``ready`` and waits until it is closed or killed. Made-up words
only; it reads nothing of the PC's.
"""

from __future__ import annotations

import ctypes
import sys

BEFORE = "before 35b"
DIALOG_TITLE = "Export report"
#: The class of the Save dialog the program draws itself (``drawn``).
DRAWN_CLASS = "IJDrawnSave35b"
DIALOG_NAME = "report.txt"
NEW_FOLDER_MARK = "new-folder-pressed.txt"

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
GWLP_WNDPROC = -4
ID_SAVE, ID_CANCEL, ID_NEW_FOLDER, ID_NAME_BOX = 1, 2, 3, 1001
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_BORDER = 0x00800000
WS_TABSTOP = 0x00010000
ES_AUTOHSCROLL = 0x0080
BS_PUSHBUTTON = 0x0000
WS_EX_NOACTIVATE = 0x08000000
SW_SHOWNOACTIVATE = 4
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
ID_COPY, ID_EXPORT = 1001, 1002
OFN_OVERWRITEPROMPT = 0x00000002
OFN_EXPLORER = 0x00080000

if sys.platform == "win32":  # importable anywhere; it runs only on Windows
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    comdlg32 = ctypes.windll.comdlg32  # type: ignore[attr-defined]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.CallWindowProcW.restype = LRESULT
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND), ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", wintypes.LPCWSTR), ("lpstrCustomFilter", wintypes.LPWSTR),
            ("nMaxCustFilter", wintypes.DWORD), ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR),
            ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR), ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR), ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD), ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", wintypes.LPARAM), ("lpfnHook", wintypes.LPVOID), ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", wintypes.LPVOID), ("dwReserved", wintypes.DWORD), ("FlagsEx", wintypes.DWORD),
        ]

    BOXES: dict[str, int] = {}

    def _text(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(1024)
        user32.GetWindowTextW(hwnd, buf, 1024)
        return buf.value

    def _export(owner: int) -> None:
        buf = ctypes.create_unicode_buffer("report.txt", 1024)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = owner
        ofn.lpstrFilter = "Text files\0*.txt\0\0"
        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
        ofn.nMaxFile = 1024
        ofn.lpstrTitle = "Export report"
        ofn.lpstrDefExt = "txt"
        ofn.Flags = OFN_EXPLORER | OFN_OVERWRITEPROMPT
        if comdlg32.GetSaveFileNameW(ctypes.byref(ofn)):
            path = buf.value
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(_text(BOXES["name"]))
            print(f"saved {path}", flush=True)
        else:
            print("cancelled", flush=True)

    KEEP: dict[str, object] = {}

    def _dialog_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_COMMAND:
            which = wparam & 0xFFFF
            if which == ID_SAVE:
                path = _text(BOXES["file"])
                try:
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(_text(BOXES["name"]))
                    print(f"saved {path}", flush=True)
                except OSError:
                    print("not saved", flush=True)
                return 0
            if which == ID_NEW_FOLDER:
                with open(NEW_FOLDER_MARK, "w", encoding="utf-8") as fh:
                    fh.write("pressed")
                return 0
            if which == ID_CANCEL:
                return 0
        return user32.CallWindowProcW(KEEP["old"], hwnd, msg, wparam, lparam)

    def _drawn_class(hinst: int) -> str:
        """A window class of the program's own for its Save dialog (not
        Windows' dialog box class), the way a program that draws its own
        dialogs has one."""
        proc = WNDPROC(lambda h, m, w, p: user32.DefWindowProcW(h, m, w, p))
        KEEP["drawn_proc"] = proc
        wc = WNDCLASSW()
        wc.lpfnWndProc = proc
        wc.hInstance = hinst
        wc.lpszClassName = DRAWN_CLASS
        wc.hbrBackground = 6  # COLOR_WINDOW + 1
        user32.RegisterClassW(ctypes.byref(wc))
        return DRAWN_CLASS

    def _owned_dialog(owner: int, hinst: int, cls: str = "#32770") -> int:
        """A dialog OWNED by ``owner`` (a Windows dialog box, or one of the
        program's own class), shown without taking the front."""
        dlg = user32.CreateWindowExW(WS_EX_NOACTIVATE, cls, DIALOG_TITLE, WS_POPUP | WS_CAPTION | WS_SYSMENU,
                                     200, 200, 460, 200, owner, None, hinst, None)
        if not dlg:
            return 0
        user32.CreateWindowExW(0, "STATIC", "File name:", WS_CHILD | WS_VISIBLE, 16, 20, 90, 24, dlg, None,
                               hinst, None)
        BOXES["file"] = user32.CreateWindowExW(0, "EDIT", DIALOG_NAME, WS_CHILD | WS_VISIBLE | WS_BORDER
                                               | ES_AUTOHSCROLL | WS_TABSTOP, 110, 20, 320, 26, dlg,
                                               ID_NAME_BOX, hinst, None)
        for text, cid, x in (("Save", ID_SAVE, 110), ("Cancel", ID_CANCEL, 220), ("New folder", ID_NEW_FOLDER, 330)):
            user32.CreateWindowExW(0, "BUTTON", text, WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                                   x, 70, 100, 28, dlg, cid, hinst, None)
        proc = WNDPROC(_dialog_proc)
        KEEP["proc"] = proc
        KEEP["old"] = user32.SetWindowLongPtrW(dlg, GWLP_WNDPROC, ctypes.cast(proc, ctypes.c_void_p))
        user32.ShowWindow(dlg, SW_SHOWNOACTIVATE)
        return int(dlg)

    def _proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_COMMAND:
            which = wparam & 0xFFFF
            if which == ID_COPY:
                user32.SetWindowTextW(BOXES["result"], _text(BOXES["name"]))
                return 0
            if which == ID_EXPORT:
                _export(hwnd)
                return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def main() -> int:
    title = sys.argv[1] if len(sys.argv) > 1 else "IJ acting test 35b"
    proc = WNDPROC(_proc)
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.lpszClassName = "IJActingTest35b"
    wc.hbrBackground = 6  # COLOR_WINDOW + 1
    user32.RegisterClassW(ctypes.byref(wc))
    top = user32.CreateWindowExW(WS_EX_NOACTIVATE, wc.lpszClassName, title, WS_OVERLAPPEDWINDOW,
                                 140, 140, 520, 260, None, None, hinst, None)
    user32.CreateWindowExW(0, "STATIC", "Name", WS_CHILD | WS_VISIBLE, 20, 20, 80, 24, top, None, hinst, None)
    BOXES["name"] = user32.CreateWindowExW(0, "EDIT", BEFORE, WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL
                                           | WS_TABSTOP, 110, 20, 360, 26, top, None, hinst, None)
    user32.CreateWindowExW(0, "BUTTON", "Copy", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                           20, 60, 100, 28, top, ID_COPY, hinst, None)
    user32.CreateWindowExW(0, "BUTTON", "Export", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON | WS_TABSTOP,
                           130, 60, 100, 28, top, ID_EXPORT, hinst, None)
    user32.CreateWindowExW(0, "STATIC", "Result", WS_CHILD | WS_VISIBLE, 20, 110, 80, 24, top, None, hinst, None)
    BOXES["result"] = user32.CreateWindowExW(0, "EDIT", "", WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL,
                                             110, 110, 360, 26, top, None, hinst, None)
    if not (top and BOXES["name"] and BOXES["result"]):
        print("failed", flush=True)
        return 1
    user32.ShowWindow(top, SW_SHOWNOACTIVATE)
    mode = sys.argv[2] if len(sys.argv) > 2 else ""
    if mode == "dialog" and not _owned_dialog(top, hinst):
        print("failed", flush=True)
        return 1
    if mode == "drawn" and not _owned_dialog(top, hinst, _drawn_class(hinst)):
        print("failed", flush=True)
        return 1
    print("ready", flush=True)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
