"""ctypes による Win32 API の定義（FC-BD-001 の C-002）。

ほかのモジュールは Win32 API を直接呼ばず、このモジュールの関数を使う。
全関数で argtypes と restype を指定する（FC-BD-001 の NFR-008）。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Any

if sys.platform != "win32":  # pragma: no cover - Windows 以外では読み込まない
    raise ImportError("focus_capture.winapi は Windows 専用です")

# 型 -----------------------------------------------------------------------
LRESULT = wintypes.LPARAM
HWINEVENTHOOK = wintypes.HANDLE
HHOOK = wintypes.HANDLE
ULONG_PTR = ctypes.c_size_t

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    HWINEVENTHOOK,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 1)]


RECT = wintypes.RECT
MSG = wintypes.MSG

# 定数 ---------------------------------------------------------------------
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
GA_ROOT = 2
PW_RENDERFULLCONTENT = 0x00000002
DIB_RGB_COLORS = 0
BI_RGB = 0
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0x00000000
WAIT_ABANDONED = 0x00000080
WAIT_TIMEOUT = 0x00000102

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_NAMECHANGE = 0x800C
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
CHILDID_SELF = 0

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_HOTKEY = 0x0312
WM_LBUTTONUP = 0x0202
WM_APP = 0x8000
PM_NOREMOVE = 0x0000
MOD_NOREPEAT = 0x4000
VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_S = 0x53

DT_RIGHT = 0x00000002
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
DT_CALCRECT = 0x00000400
DT_NOPREFIX = 0x00000800
TRANSPARENT = 1
FW_NORMAL = 400
DEFAULT_CHARSET = 1
OUT_DEFAULT_PRECIS = 0
CLIP_DEFAULT_PRECIS = 0
ANTIALIASED_QUALITY = 4
DEFAULT_PITCH = 0
WDA_EXCLUDEFROMCAPTURE = 0x00000011

# 関数 ---------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

FUNCTIONS: list[Any] = []


def _fn(dll: ctypes.WinDLL, name: str, restype: Any, *argtypes: Any) -> Any:
    function = getattr(dll, name)
    function.argtypes = list(argtypes)
    function.restype = restype
    FUNCTIONS.append(function)
    return function


H = wintypes.HANDLE
HWND = wintypes.HWND
HDC = wintypes.HDC
BOOL = wintypes.BOOL
UINT = wintypes.UINT
DWORD = wintypes.DWORD
INT = ctypes.c_int

# user32
SetProcessDpiAwarenessContext = _fn(_user32, "SetProcessDpiAwarenessContext", BOOL, H)
GetForegroundWindow = _fn(_user32, "GetForegroundWindow", HWND)
GetAncestor = _fn(_user32, "GetAncestor", HWND, HWND, UINT)
GetWindowThreadProcessId = _fn(
    _user32, "GetWindowThreadProcessId", DWORD, HWND, ctypes.POINTER(DWORD)
)
GetClassNameW = _fn(_user32, "GetClassNameW", INT, HWND, wintypes.LPWSTR, INT)
GetWindowTextLengthW = _fn(_user32, "GetWindowTextLengthW", INT, HWND)
GetWindowTextW = _fn(_user32, "GetWindowTextW", INT, HWND, wintypes.LPWSTR, INT)
IsIconic = _fn(_user32, "IsIconic", BOOL, HWND)
SetForegroundWindow = _fn(_user32, "SetForegroundWindow", BOOL, HWND)
IsWindow = _fn(_user32, "IsWindow", BOOL, HWND)
IsWindowVisible = _fn(_user32, "IsWindowVisible", BOOL, HWND)
EnumWindows = _fn(_user32, "EnumWindows", BOOL, WNDENUMPROC, wintypes.LPARAM)
GetWindowRect = _fn(_user32, "GetWindowRect", BOOL, HWND, ctypes.POINTER(RECT))
PrintWindow = _fn(_user32, "PrintWindow", BOOL, HWND, HDC, UINT)
GetDC = _fn(_user32, "GetDC", HDC, HWND)
ReleaseDC = _fn(_user32, "ReleaseDC", INT, HWND, HDC)
GetDpiForWindow = _fn(_user32, "GetDpiForWindow", UINT, HWND)
SetWinEventHook = _fn(
    _user32,
    "SetWinEventHook",
    HWINEVENTHOOK,
    DWORD,
    DWORD,
    wintypes.HMODULE,
    WINEVENTPROC,
    DWORD,
    DWORD,
    DWORD,
)
UnhookWinEvent = _fn(_user32, "UnhookWinEvent", BOOL, HWINEVENTHOOK)
SetWindowsHookExW = _fn(
    _user32, "SetWindowsHookExW", HHOOK, INT, HOOKPROC, wintypes.HINSTANCE, DWORD
)
UnhookWindowsHookEx = _fn(_user32, "UnhookWindowsHookEx", BOOL, HHOOK)
CallNextHookEx = _fn(
    _user32, "CallNextHookEx", LRESULT, HHOOK, INT, wintypes.WPARAM, wintypes.LPARAM
)
RegisterHotKey = _fn(_user32, "RegisterHotKey", BOOL, HWND, INT, UINT, UINT)
UnregisterHotKey = _fn(_user32, "UnregisterHotKey", BOOL, HWND, INT)
GetMessageW = _fn(_user32, "GetMessageW", BOOL, ctypes.POINTER(MSG), HWND, UINT, UINT)
PeekMessageW = _fn(_user32, "PeekMessageW", BOOL, ctypes.POINTER(MSG), HWND, UINT, UINT, UINT)
TranslateMessage = _fn(_user32, "TranslateMessage", BOOL, ctypes.POINTER(MSG))
DispatchMessageW = _fn(_user32, "DispatchMessageW", LRESULT, ctypes.POINTER(MSG))
PostThreadMessageW = _fn(
    _user32, "PostThreadMessageW", BOOL, DWORD, UINT, wintypes.WPARAM, wintypes.LPARAM
)
GetAsyncKeyState = _fn(_user32, "GetAsyncKeyState", wintypes.SHORT, INT)
DrawTextW = _fn(_user32, "DrawTextW", INT, HDC, wintypes.LPCWSTR, INT, ctypes.POINTER(RECT), UINT)
FillRect = _fn(_user32, "FillRect", INT, HDC, ctypes.POINTER(RECT), wintypes.HBRUSH)
SetWindowDisplayAffinity = _fn(_user32, "SetWindowDisplayAffinity", BOOL, HWND, DWORD)

# gdi32
CreateCompatibleDC = _fn(_gdi32, "CreateCompatibleDC", HDC, HDC)
DeleteDC = _fn(_gdi32, "DeleteDC", BOOL, HDC)
CreateDIBSection = _fn(
    _gdi32,
    "CreateDIBSection",
    wintypes.HBITMAP,
    HDC,
    ctypes.POINTER(BITMAPINFO),
    UINT,
    ctypes.POINTER(ctypes.c_void_p),
    H,
    DWORD,
)
SelectObject = _fn(_gdi32, "SelectObject", wintypes.HGDIOBJ, HDC, wintypes.HGDIOBJ)
DeleteObject = _fn(_gdi32, "DeleteObject", BOOL, wintypes.HGDIOBJ)
BitBlt = _fn(_gdi32, "BitBlt", BOOL, HDC, INT, INT, INT, INT, HDC, INT, INT, DWORD)
GdiFlush = _fn(_gdi32, "GdiFlush", BOOL)
CreateFontW = _fn(
    _gdi32,
    "CreateFontW",
    wintypes.HFONT,
    INT,
    INT,
    INT,
    INT,
    INT,
    DWORD,
    DWORD,
    DWORD,
    DWORD,
    DWORD,
    DWORD,
    DWORD,
    DWORD,
    wintypes.LPCWSTR,
)
SetTextColor = _fn(_gdi32, "SetTextColor", wintypes.COLORREF, HDC, wintypes.COLORREF)
SetBkMode = _fn(_gdi32, "SetBkMode", INT, HDC, INT)
CreateSolidBrush = _fn(_gdi32, "CreateSolidBrush", wintypes.HBRUSH, wintypes.COLORREF)

# kernel32
GetCurrentThreadId = _fn(_kernel32, "GetCurrentThreadId", DWORD)
OpenProcess = _fn(_kernel32, "OpenProcess", H, DWORD, BOOL, DWORD)
QueryFullProcessImageNameW = _fn(
    _kernel32,
    "QueryFullProcessImageNameW",
    BOOL,
    H,
    DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(DWORD),
)
CloseHandle = _fn(_kernel32, "CloseHandle", BOOL, H)
CreateMutexW = _fn(_kernel32, "CreateMutexW", H, ctypes.c_void_p, BOOL, wintypes.LPCWSTR)
WaitForSingleObject = _fn(_kernel32, "WaitForSingleObject", DWORD, H, DWORD)
ReleaseMutex = _fn(_kernel32, "ReleaseMutex", BOOL, H)
GetModuleHandleW = _fn(_kernel32, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)

# dwmapi
DwmGetWindowAttribute = _fn(
    _dwmapi, "DwmGetWindowAttribute", ctypes.HRESULT, HWND, DWORD, ctypes.c_void_p, DWORD
)


def last_error() -> OSError:
    """直前の Win32 API のエラーを OSError にする。"""
    return ctypes.WinError(ctypes.get_last_error())
