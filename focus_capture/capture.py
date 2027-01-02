"""撮影、黒画像の判定、日時の焼き込み（FC-DD-001 の F-006〜F-008）。

画面に依存しない部分（画像処理・判定と撮影手順）は Win32 API なしでテストできるよう、
Win32 の撮影処理は `Win32WindowSystem` に分けている。
"""

from __future__ import annotations

import hashlib
import struct
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from focus_capture.rules import (
    CAPTURE_AUTO,
    CAPTURE_PRINTWINDOW,
    CAPTURE_SCREEN,
    WindowInfo,
)

BLANK_GRID = 128
BLANK_THRESHOLD = 0.995
ACTIVATE_WAIT = 0.2  # 撮影ボタンで対象を前面に戻してから撮るまでの秒数

NOTE_MINIMIZED = "最小化"
NOTE_NOT_FOREGROUND = "前面にない"
NOTE_BLANK = "黒画像"
NOTE_RETAKEN = "screenで撮り直し"


# 画像 ------------------------------------------------------------------------


@dataclass(frozen=True)
class Image:
    """32bit BGRA、トップダウンの画像。`pixel_hash` は焼き込み前の画素の sha256。"""

    width: int
    height: int
    pixels: bytes
    pixel_hash: str


def pixel_hash(width: int, height: int, pixels: bytes) -> str:
    return hashlib.sha256(struct.pack("<II", width, height) + pixels).hexdigest()


def make_image(width: int, height: int, pixels: bytes) -> Image:
    if len(pixels) != width * height * 4:
        raise ValueError("画素の長さが幅 × 高さ × 4 と一致しません")
    return Image(width, height, pixels, pixel_hash(width, height, pixels))


def crop(image: Image, x: int, y: int, width: int, height: int) -> Image:
    """画像の一部を切り出す。範囲は画像の内側に収める。"""
    left = max(0, min(x, image.width))
    top = max(0, min(y, image.height))
    right = max(0, min(x + width, image.width))
    bottom = max(0, min(y + height, image.height))
    width = right - left
    height = bottom - top
    if width <= 0 or height <= 0:
        raise ValueError("切り出す範囲が空です")
    if (left, top, width, height) == (0, 0, image.width, image.height):
        return image
    stride = image.width * 4
    rows = [
        image.pixels[(top + row) * stride + left * 4 : (top + row) * stride + (left + width) * 4]
        for row in range(height)
    ]
    return make_image(width, height, b"".join(rows))


def is_blank(image: Image, grid: int = BLANK_GRID, threshold: float = BLANK_THRESHOLD) -> bool:
    """格子点の画素を調べ、ほぼ単色なら真を返す（FC-DD-001 の F-007）。"""
    if image.width <= 0 or image.height <= 0:
        return True
    columns = min(image.width, grid)
    rows = min(image.height, grid)
    xs = [(2 * i + 1) * image.width // (2 * columns) for i in range(columns)]
    ys = [(2 * j + 1) * image.height // (2 * rows) for j in range(rows)]
    stride = image.width * 4
    counts: Counter[bytes] = Counter()
    for y in ys:
        base = y * stride
        for x in xs:
            offset = base + x * 4
            counts[image.pixels[offset : offset + 3]] += 1
    total = columns * rows
    return counts.most_common(1)[0][1] >= threshold * total


# 撮影の失敗 --------------------------------------------------------------------


class CaptureSkip(Exception):
    """撮影スキップ（最小化、前面にない）。"""


class CaptureFailed(Exception):
    """撮影の失敗（黒画像、撮影エラー）。"""


class WindowSystem(Protocol):
    """ウィンドウの情報取得と撮影。本番は `Win32WindowSystem`、テストは偽物を使う。"""

    own_pid: int

    def get_window_info(self, hwnd: int) -> WindowInfo | None: ...

    def is_minimized(self, hwnd: int) -> bool: ...

    def is_foreground(self, hwnd: int) -> bool: ...

    def activate(self, hwnd: int) -> None: ...

    def grab_printwindow(self, hwnd: int) -> Image: ...

    def grab_screen(self, hwnd: int) -> Image: ...

    def burn_in(self, image: Image, text: str, hwnd: int) -> Image: ...

    def beep_warning(self) -> None: ...

    def beep_ok(self) -> None: ...


def error_note(error: BaseException) -> str:
    return f"撮影エラー: {type(error).__name__}"


def take_picture(ws: WindowSystem, hwnd: int, method: str) -> tuple[Image, str]:
    """ルールの撮影方式で撮る。戻り値は画像と CSV の備考（FC-DD-001 の F-006）。"""
    if ws.is_minimized(hwnd):
        raise CaptureSkip(NOTE_MINIMIZED)

    def screen() -> Image:
        if not ws.is_foreground(hwnd):
            raise CaptureSkip(NOTE_NOT_FOREGROUND)
        try:
            return ws.grab_screen(hwnd)
        except OSError as error:
            raise CaptureFailed(error_note(error)) from error

    if method == CAPTURE_SCREEN:
        image = screen()
    elif method == CAPTURE_PRINTWINDOW:
        try:
            image = ws.grab_printwindow(hwnd)
        except (OSError, ValueError) as error:
            raise CaptureFailed(error_note(error)) from error
    elif method == CAPTURE_AUTO:
        first_note = NOTE_BLANK
        try:
            image = ws.grab_printwindow(hwnd)
            if not is_blank(image):
                return image, ""
        except (OSError, ValueError) as error:
            first_note = error_note(error)
        try:
            image = screen()
        except CaptureSkip as error:
            raise CaptureFailed(first_note) from error
        if is_blank(image):
            raise CaptureFailed(NOTE_BLANK)
        return image, NOTE_RETAKEN
    else:
        raise CaptureFailed(f"撮影エラー: 未知の方式 {method}")
    if is_blank(image):
        raise CaptureFailed(NOTE_BLANK)
    return image, ""


# Win32 の撮影 -----------------------------------------------------------------


class Win32WindowSystem:
    """Win32 API によるウィンドウ情報の取得と撮影。Windows でだけ使う。"""

    def __init__(self) -> None:
        import ctypes
        import os
        from ctypes import wintypes

        from focus_capture import winapi

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._w = winapi
        self.own_pid = os.getpid()

    # 情報 ----------------------------------------------------------------------
    def _root(self, hwnd: int) -> int:
        root = self._w.GetAncestor(hwnd, self._w.GA_ROOT)
        return int(root) if root else hwnd

    def get_window_info(self, hwnd: int) -> WindowInfo | None:
        import ntpath

        w = self._w
        ctypes = self._ctypes
        root = self._root(hwnd)
        if not w.IsWindow(root):
            return None
        pid = w.DWORD()
        w.GetWindowThreadProcessId(root, ctypes.byref(pid))
        class_buffer = ctypes.create_unicode_buffer(256)
        w.GetClassNameW(root, class_buffer, len(class_buffer))
        length = w.GetWindowTextLengthW(root)
        title_buffer = ctypes.create_unicode_buffer(max(length, 0) + 1)
        w.GetWindowTextW(root, title_buffer, len(title_buffer))
        process_name = ""
        handle = w.OpenProcess(w.PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                path_buffer = ctypes.create_unicode_buffer(32768)
                size = w.DWORD(len(path_buffer))
                if w.QueryFullProcessImageNameW(handle, 0, path_buffer, ctypes.byref(size)):
                    process_name = ntpath.basename(path_buffer.value)
            finally:
                w.CloseHandle(handle)
        return WindowInfo(
            root, int(pid.value), process_name, class_buffer.value, title_buffer.value
        )

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self._w.IsIconic(hwnd))

    def _is_cloaked(self, hwnd: int) -> bool:
        """UWP の裏にいるウィンドウなど、見えないのに可視扱いのものを除く。"""
        cloaked = self._ctypes.c_int(0)
        try:
            self._w.DwmGetWindowAttribute(
                hwnd,
                self._w.DWMWA_CLOAKED,
                self._ctypes.byref(cloaked),
                self._ctypes.sizeof(cloaked),
            )
        except OSError:
            return False
        return cloaked.value != 0

    def list_windows(self) -> list[WindowInfo]:
        """タイトルのある可視のトップレベルウィンドウを、前面に近い順に返す。自プロセスは除く。"""
        w = self._w
        found: list[int] = []

        def collect(hwnd: int | None, _lparam: int) -> bool:
            if hwnd and w.IsWindowVisible(hwnd) and not self._is_cloaked(int(hwnd)):
                found.append(int(hwnd))
            return True

        callback = w.WNDENUMPROC(collect)
        if not w.EnumWindows(callback, 0):
            raise w.last_error()
        windows: list[WindowInfo] = []
        for hwnd in found:
            info = self.get_window_info(hwnd)
            if info is not None and info.title and info.pid != self.own_pid:
                windows.append(info)
        return windows

    def is_foreground(self, hwnd: int) -> bool:
        foreground = self._w.GetForegroundWindow()
        return bool(foreground) and self._root(int(foreground)) == hwnd

    def activate(self, hwnd: int) -> None:
        """対象を前面にし、描き直されるまで少し待つ。前面にできなくても例外にしない。"""
        if self.is_foreground(hwnd):
            return
        if self._w.SetForegroundWindow(hwnd):
            time.sleep(ACTIVATE_WAIT)

    def _window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rect = self._w.RECT()
        if not self._w.GetWindowRect(hwnd, self._ctypes.byref(rect)):
            raise self._w.last_error()
        return rect.left, rect.top, rect.right, rect.bottom

    def _frame_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rect = self._w.RECT()
        try:
            self._w.DwmGetWindowAttribute(
                hwnd,
                self._w.DWMWA_EXTENDED_FRAME_BOUNDS,
                self._ctypes.byref(rect),
                self._ctypes.sizeof(rect),
            )
        except OSError:
            return self._window_rect(hwnd)
        return rect.left, rect.top, rect.right, rect.bottom

    # 撮影 ----------------------------------------------------------------------
    def _with_dib(
        self, width: int, height: int, draw: Callable[[int, int], None], initial: bytes = b""
    ) -> bytes:
        """トップダウン 32bit の DIB を作り、描画してから画素を読み出す。"""
        w = self._w
        ctypes = self._ctypes
        if width <= 0 or height <= 0:
            raise OSError("ウィンドウの大きさが 0 です")
        screen_dc = w.GetDC(None)
        if not screen_dc:
            raise w.last_error()
        memory_dc = w.CreateCompatibleDC(screen_dc)
        bitmap = None
        old = None
        try:
            if not memory_dc:
                raise w.last_error()
            info = w.BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(w.BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            info.bmiHeader.biHeight = -height
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = w.BI_RGB
            bits = ctypes.c_void_p()
            bitmap = w.CreateDIBSection(
                screen_dc, ctypes.byref(info), w.DIB_RGB_COLORS, ctypes.byref(bits), None, 0
            )
            if not bitmap or not bits.value:
                raise w.last_error()
            size = width * height * 4
            if initial:
                ctypes.memmove(bits.value, initial, size)
            old = w.SelectObject(memory_dc, bitmap)
            draw(int(memory_dc), int(screen_dc))
            w.GdiFlush()
            return ctypes.string_at(bits.value, size)
        finally:
            if old:
                w.SelectObject(memory_dc, old)
            if bitmap:
                w.DeleteObject(bitmap)
            if memory_dc:
                w.DeleteDC(memory_dc)
            w.ReleaseDC(None, screen_dc)

    def grab_printwindow(self, hwnd: int) -> Image:
        w = self._w
        left, top, right, bottom = self._window_rect(hwnd)
        width, height = right - left, bottom - top

        def draw(memory_dc: int, _screen_dc: int) -> None:
            if not w.PrintWindow(hwnd, memory_dc, w.PW_RENDERFULLCONTENT):
                raise w.last_error()

        image = make_image(width, height, self._with_dib(width, height, draw))
        frame_left, frame_top, frame_right, frame_bottom = self._frame_rect(hwnd)
        return crop(
            image,
            frame_left - left,
            frame_top - top,
            frame_right - frame_left,
            frame_bottom - frame_top,
        )

    def grab_screen(self, hwnd: int) -> Image:
        w = self._w
        left, top, right, bottom = self._frame_rect(hwnd)
        width, height = right - left, bottom - top

        def draw(memory_dc: int, screen_dc: int) -> None:
            if not w.BitBlt(
                memory_dc, 0, 0, width, height, screen_dc, left, top, w.SRCCOPY | w.CAPTUREBLT
            ):
                raise w.last_error()

        return make_image(width, height, self._with_dib(width, height, draw))

    def burn_in(self, image: Image, text: str, hwnd: int) -> Image:
        """画像の右下に1行の文字を描く（FC-DD-001 の F-008）。`pixel_hash` は変えない。"""
        w = self._w
        ctypes = self._ctypes
        dpi = int(w.GetDpiForWindow(hwnd)) or 96
        margin = 4

        def draw(memory_dc: int, _screen_dc: int) -> None:
            font = w.CreateFontW(
                -(12 * dpi // 72),
                0,
                0,
                0,
                w.FW_NORMAL,
                0,
                0,
                0,
                w.DEFAULT_CHARSET,
                w.OUT_DEFAULT_PRECIS,
                w.CLIP_DEFAULT_PRECIS,
                w.ANTIALIASED_QUALITY,
                w.DEFAULT_PITCH,
                "Meiryo UI",
            )
            if not font:
                raise w.last_error()
            old_font = w.SelectObject(memory_dc, font)
            brush = w.CreateSolidBrush(0x000000)
            try:
                flags = w.DT_SINGLELINE | w.DT_NOPREFIX
                measure = w.RECT(0, 0, 0, 0)
                w.DrawTextW(memory_dc, text, -1, ctypes.byref(measure), flags | w.DT_CALCRECT)
                text_width = measure.right - measure.left
                text_height = measure.bottom - measure.top
                right = image.width - margin
                bottom = image.height - margin
                background = w.RECT(
                    right - text_width - 2 * margin, bottom - text_height - margin, right, bottom
                )
                w.FillRect(memory_dc, ctypes.byref(background), brush)
                w.SetBkMode(memory_dc, w.TRANSPARENT)
                w.SetTextColor(memory_dc, 0x00FFFFFF)
                area = w.RECT(background.left, background.top, right - margin, bottom)
                w.DrawTextW(
                    memory_dc, text, -1, ctypes.byref(area), flags | w.DT_RIGHT | w.DT_VCENTER
                )
            finally:
                w.SelectObject(memory_dc, old_font)
                w.DeleteObject(font)
                w.DeleteObject(brush)

        pixels = self._with_dib(image.width, image.height, draw, initial=image.pixels)
        return Image(image.width, image.height, pixels, image.pixel_hash)

    # 音 ------------------------------------------------------------------------
    def beep_warning(self) -> None:
        import winsound

        winsound.MessageBeep(winsound.MB_ICONHAND)

    def beep_ok(self) -> None:
        import winsound

        winsound.MessageBeep(winsound.MB_OK)
