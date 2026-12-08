"""Remember the Windows frame of GreyBrowser's separate browser window."""

import os
import sys


if sys.platform == "win32":
    from ctypes import POINTER, Structure, WINFUNCTYPE, WinDLL, byref, c_int, sizeof
    from ctypes.wintypes import BOOL, DWORD, HWND, LPARAM, RECT, UINT

    win = WinDLL("user32")
    callback_type = WINFUNCTYPE(BOOL, HWND, LPARAM)
    win.EnumWindows.argtypes = [callback_type, LPARAM]
    win.IsWindowVisible.argtypes = [HWND]
    win.IsIconic.argtypes = win.IsZoomed.argtypes = [HWND]
    win.SetWindowPos.argtypes = [HWND, HWND, c_int, c_int, c_int, c_int, UINT]

    class MonitorInfo(Structure):
        _fields_ = [("size", DWORD), ("monitor", RECT), ("work", RECT), ("flags", DWORD)]

    win.GetWindowThreadProcessId.argtypes = [HWND, POINTER(DWORD)]
    win.GetWindowRect.argtypes = [HWND, POINTER(RECT)]
    win.MonitorFromRect.argtypes = [POINTER(RECT), DWORD]
    win.MonitorFromRect.restype = HWND
    win.GetMonitorInfoW.argtypes = [HWND, POINTER(MonitorInfo)]

    def windows():
        owned = set()

        @callback_type
        def append(hwnd, _unused):
            pid = DWORD()
            win.GetWindowThreadProcessId(hwnd, byref(pid))
            if pid.value == os.getpid() and win.IsWindowVisible(hwnd):
                owned.add(hwnd)
            return True

        win.EnumWindows(append, 0)
        return owned

    def capture(hwnd):
        if hwnd is None or hwnd not in windows() or win.IsIconic(hwnd) or win.IsZoomed(hwnd):
            return None
        rect = RECT()
        if win.GetWindowRect(hwnd, byref(rect)):
            return [rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top]
        return None

    def restore(hwnd, geometry):
        if not valid(geometry) or hwnd not in windows():
            return
        x, y, width, height = geometry
        desired = RECT(x, y, x+width, y+height)
        monitor = win.MonitorFromRect(byref(desired), 2)
        info = MonitorInfo(size=sizeof(MonitorInfo))
        if not win.GetMonitorInfoW(monitor, byref(info)):
            return
        width = min(width, info.work.right-info.work.left)
        height = min(height, info.work.bottom-info.work.top)
        x = max(info.work.left, min(info.work.right-width, x))
        y = max(info.work.top, min(info.work.bottom-height, y))
        win.SetWindowPos(hwnd, None, x, y, width, height, 0x0014)
else:
    def windows():
        return set()

    def capture(_hwnd):
        return None

    def restore(_hwnd, _geometry):
        return


def valid(value):
    return (isinstance(value, list) and len(value) == 4
            and all(type(item) is int and abs(item) < 100000 for item in value)
            and all(item >= 100 for item in value[2:]))
