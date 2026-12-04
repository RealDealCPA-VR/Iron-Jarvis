"""A window for the 35-a real-window test, started by the test itself.

Run as a separate process (``python desktop_window.py <title>``): it opens one
ordinary Windows window with a text box holding :data:`VISIBLE` and a
password box holding :data:`HIDDEN` (a made-up value, not shaped like any
real credential), prints ``ready`` and waits until it is closed or killed.
It never reads anything; it is only there to be read.
"""

from __future__ import annotations

import ctypes
import sys

VISIBLE = "Plain words for the reading test 35a"
HIDDEN = "never-shown-35a-placeholder"

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_BORDER = 0x00800000
ES_PASSWORD = 0x0020
ES_AUTOHSCROLL = 0x0080
WM_DESTROY = 0x0002

if sys.platform == "win32":  # importable anywhere; it runs only on Windows
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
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

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    def _proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def main() -> int:
    title = sys.argv[1] if len(sys.argv) > 1 else "IJ reading test 35a"
    proc = WNDPROC(_proc)
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.lpszClassName = "IJReadingTest35a"
    wc.hbrBackground = 6  # COLOR_WINDOW + 1
    user32.RegisterClassW(ctypes.byref(wc))
    top = user32.CreateWindowExW(0, wc.lpszClassName, title, WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                 120, 120, 520, 220, None, None, hinst, None)
    note = user32.CreateWindowExW(0, "EDIT", VISIBLE, WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL,
                                  20, 20, 460, 28, top, None, hinst, None)
    secret = user32.CreateWindowExW(0, "EDIT", HIDDEN, WS_CHILD | WS_VISIBLE | WS_BORDER | ES_PASSWORD,
                                    20, 70, 460, 28, top, None, hinst, None)
    if not (top and note and secret):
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
