"""撮影ワーカー、撮影、黒画像の判定、日時の焼き込み（FC-DD-001 の F-005〜F-008）。

画面に依存しない部分（判定と要求の処理）は Win32 API なしでテストできるよう、
Win32 の撮影処理は `Win32WindowSystem` に分けている。
"""

from __future__ import annotations

import hashlib
import queue
import struct
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from focus_capture import pngwriter
from focus_capture.report import ReportError, generate_report
from focus_capture.rules import (
    CAPTURE_AUTO,
    CAPTURE_PRINTWINDOW,
    CAPTURE_SCREEN,
    DELAYED_TRIGGERS,
    MANUAL_TRIGGERS,
    TRIGGER_BUTTON,
    TRIGGER_CLI,
    Config,
    MatchResult,
    WindowInfo,
    fallback_match,
    match_rule,
)
from focus_capture.storage import (
    KIND_CAPTURE,
    KIND_DELETE,
    KIND_FAIL,
    KIND_MODE,
    KIND_SKIP,
    MODE_AUTO,
    MODE_MANUAL,
    MODE_STOP,
    LogRecord,
    SavedImage,
    Storage,
    StorageError,
)

BLANK_GRID = 128
BLANK_THRESHOLD = 0.995
ACTIVATE_WAIT = 0.2  # 撮影ボタンで対象を前面に戻してから撮るまでの秒数

NOTE_NOT_TARGET = "対象外"
NOTE_MIN_INTERVAL = "最短間隔"
NOTE_DUPLICATE = "重複"
NOTE_MINIMIZED = "最小化"
NOTE_NOT_FOREGROUND = "前面にない"
NOTE_BLANK = "黒画像"
NOTE_RETAKEN = "screenで撮り直し"

# 撮影要求キューの要求（FC-DD-001 の 2.3）--------------------------------------


@dataclass(frozen=True)
class TriggerEvent:
    kind: str
    hwnd: int
    at: float


@dataclass(frozen=True)
class DeleteLastRequest:
    pass


@dataclass(frozen=True)
class ReportRequest:
    case_id: str
    day: date


@dataclass(frozen=True)
class ModeChangedRequest:
    old_mode: str
    new_mode: str


@dataclass(frozen=True)
class WatcherErrorRequest:
    note: str


@dataclass(frozen=True)
class StopRequest:
    pass


Request = (
    TriggerEvent
    | DeleteLastRequest
    | ReportRequest
    | ModeChangedRequest
    | WatcherErrorRequest
    | StopRequest
)


@dataclass(frozen=True)
class UiNotice:
    kind: str  # saved / skipped / failed / deleted / report / warning
    message: str
    file_name: str | None = None
    path: str | None = None


@dataclass(frozen=True)
class Session:
    mode: str = MODE_STOP
    case_id: str = ""
    step_name: str = ""


class SessionState:
    """メインスレッドとワーカーが共有するモード・案件ID・手順名。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session = Session()

    def snapshot(self) -> Session:
        with self._lock:
            return self._session

    def update(
        self,
        *,
        mode: str | None = None,
        case_id: str | None = None,
        step_name: str | None = None,
    ) -> None:
        with self._lock:
            current = self._session
            self._session = Session(
                mode=current.mode if mode is None else mode,
                case_id=current.case_id if case_id is None else case_id,
                step_name=current.step_name if step_name is None else step_name,
            )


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
    x = max(0, min(x, image.width))
    y = max(0, min(y, image.height))
    width = max(0, min(width, image.width - x))
    height = max(0, min(height, image.height - y))
    if width == 0 or height == 0:
        raise ValueError("切り出す範囲が空です")
    if (x, y, width, height) == (0, 0, image.width, image.height):
        return image
    stride = image.width * 4
    rows = [
        image.pixels[(y + row) * stride + x * 4 : (y + row) * stride + (x + width) * 4]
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


def _error_note(error: BaseException) -> str:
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
            raise CaptureFailed(_error_note(error)) from error

    if method == CAPTURE_SCREEN:
        image = screen()
    elif method == CAPTURE_PRINTWINDOW:
        try:
            image = ws.grab_printwindow(hwnd)
        except OSError as error:
            raise CaptureFailed(_error_note(error)) from error
    elif method == CAPTURE_AUTO:
        first_note = NOTE_BLANK
        try:
            image = ws.grab_printwindow(hwnd)
            if not is_blank(image):
                return image, ""
        except OSError as error:
            first_note = _error_note(error)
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


# 撮影ワーカー ------------------------------------------------------------------


@dataclass
class _Pending:
    deadline: float
    event: TriggerEvent
    rule_name: str


@dataclass(frozen=True)
class CaptureResult:
    """直前の撮影要求の結果。CLI（FC-DD-001 の F-009）が結果の JSON を作るために読む。"""

    kind: str  # KIND_CAPTURE / KIND_SKIP / KIND_FAIL
    note: str
    rule_name: str
    label: str
    path: Path | None = None


@dataclass(frozen=True)
class _LastSaved:
    saved: SavedImage
    case_id: str
    when: datetime
    mode: str
    trigger: str
    rule_name: str
    label: str
    step_name: str


class CaptureWorker:
    """撮影要求キューを処理する（FC-DD-001 の F-005）。"""

    def __init__(
        self,
        config: Config,
        storage: Storage,
        session: SessionState,
        requests: queue.Queue[Request],
        notify: Callable[[UiNotice], None],
        ws: WindowSystem,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.config = config
        self.storage = storage
        self.session = session
        self.requests = requests
        self.notify = notify
        self.ws = ws
        self.clock = clock
        self.now = now
        self._pending: dict[tuple[str, int, str], _Pending] = {}
        self._last_saved: _LastSaved | None = None
        self._last_pixel_hash: str | None = None
        self._last_saved_at: float | None = None
        self.last_result: CaptureResult | None = None

    # ループ ------------------------------------------------------------------
    def run(self) -> None:
        while True:
            timeout = self._next_timeout()
            try:
                request = self.requests.get(timeout=timeout)
            except queue.Empty:
                self.process_due()
                continue
            if isinstance(request, StopRequest):
                return
            try:
                self.handle(request)
            except Exception as error:  # ワーカーは想定外の例外でも止めない
                self.notify(UiNotice("failed", f"処理に失敗しました: {type(error).__name__}"))
            self.process_due()

    def _next_timeout(self) -> float | None:
        if not self._pending:
            return None
        deadline = min(item.deadline for item in self._pending.values())
        return max(0.0, deadline - self.clock())

    def handle(self, request: Request) -> None:
        if isinstance(request, TriggerEvent):
            self._on_trigger(request)
        elif isinstance(request, DeleteLastRequest):
            self._on_delete()
        elif isinstance(request, ReportRequest):
            self._on_report(request)
        elif isinstance(request, ModeChangedRequest):
            self._on_mode_changed(request)
        elif isinstance(request, WatcherErrorRequest):
            self._on_watcher_error(request)

    def process_due(self) -> None:
        """期限が来た待ち時間の撮影を行う。"""
        now = self.clock()
        due = [key for key, item in self._pending.items() if item.deadline <= now]
        for key in sorted(due, key=lambda k: self._pending[k].deadline):
            item = self._pending.pop(key)
            session = self.session.snapshot()
            if session.mode != MODE_AUTO:
                continue
            info = self._window_info(item.event.hwnd)
            if info is None:
                continue
            match = match_rule(self.config.rules, info)
            if match is None or match.rule.name != item.rule_name:
                continue
            self._after_delay(item.event, info, match, session)

    # トリガー ------------------------------------------------------------------
    def _window_info(self, hwnd: int) -> WindowInfo | None:
        if not hwnd:
            return None
        return self.ws.get_window_info(hwnd)

    def _on_trigger(self, event: TriggerEvent) -> None:
        session = self.session.snapshot()
        if session.mode == MODE_STOP:
            return
        if session.mode == MODE_MANUAL and event.kind not in MANUAL_TRIGGERS:
            return
        if not session.case_id:
            return
        info = self._window_info(event.hwnd)
        if info is not None and info.pid == self.ws.own_pid:
            return
        match = match_rule(self.config.rules, info) if info is not None else None
        if match is None and info is not None and event.kind in MANUAL_TRIGGERS:
            # 手動撮影は利用者が対象を選んで押すため、ルールに一致しなくても撮る。
            match = fallback_match(info)
        if match is None:
            if event.kind in MANUAL_TRIGGERS:
                self._skip(session, event.kind, None, NOTE_NOT_TARGET, warn=True)
            return
        if event.kind not in MANUAL_TRIGGERS and event.kind not in match.rule.triggers:
            return
        if event.kind in DELAYED_TRIGGERS and match.rule.delay_ms > 0:
            assert info is not None
            key = (match.rule.name, info.hwnd, event.kind)
            deadline = event.at + match.rule.delay_ms / 1000
            self._pending[key] = _Pending(deadline, replace(event, hwnd=info.hwnd), match.rule.name)
            return
        assert info is not None
        self._after_delay(event, info, match, session)

    def _after_delay(
        self, event: TriggerEvent, info: WindowInfo, match: MatchResult, session: Session
    ) -> None:
        if event.kind not in MANUAL_TRIGGERS and self._last_saved_at is not None:
            elapsed_ms = (self.clock() - self._last_saved_at) * 1000
            if elapsed_ms < self.config.settings.min_interval_ms:
                self._skip(session, event.kind, match, NOTE_MIN_INTERVAL)
                return
        self._capture(event.kind, info, match, session)

    def _capture(
        self, trigger: str, info: WindowInfo, match: MatchResult, session: Session
    ) -> None:
        rule = match.rule
        warn = trigger in MANUAL_TRIGGERS
        if trigger in (TRIGGER_BUTTON, TRIGGER_CLI) and not self.ws.is_minimized(info.hwnd):
            # ボタンを押すとバーが前面になり、CLI は対象を前面にしないまま呼ばれる。
            # どちらも撮影の前に対象を前面へ戻す。
            self.ws.activate(info.hwnd)
        try:
            image, note = take_picture(self.ws, info.hwnd, rule.capture)
        except CaptureSkip as skip:
            self._skip(session, trigger, match, str(skip), warn=warn)
            return
        except CaptureFailed as failure:
            self._fail(session, trigger, match, str(failure))
            return
        if image.pixel_hash == self._last_pixel_hash:
            self._skip(session, trigger, match, NOTE_DUPLICATE, warn=warn)
            return
        when = self.now()
        rendered = image
        if self.config.settings.burn_in:
            text = f"{when:%Y-%m-%d %H:%M:%S} {rule.name} {match.label}"
            try:
                rendered = self.ws.burn_in(image, text, info.hwnd)
            except OSError as error:
                self._fail(session, trigger, match, _error_note(error), when=when)
                return
        png = pngwriter.encode_png(rendered.width, rendered.height, rendered.pixels)
        try:
            saved = self.storage.save_image(
                session.case_id, when, rule.name, match.label, session.step_name, png
            )
        except StorageError as error:
            self._fail(session, trigger, match, str(error), when=when)
            return
        self._last_pixel_hash = image.pixel_hash
        self._last_saved_at = self.clock()
        self.last_result = CaptureResult(KIND_CAPTURE, note, rule.name, match.label, saved.path)
        self._last_saved = _LastSaved(
            saved,
            session.case_id,
            when,
            session.mode,
            trigger,
            rule.name,
            match.label,
            session.step_name,
        )
        record = LogRecord(
            when=when,
            kind=KIND_CAPTURE,
            mode=session.mode,
            trigger=trigger,
            rule_name=rule.name,
            label=match.label,
            step_name=session.step_name,
            file_path=saved.rel_path,
            sha256=saved.sha256,
            note=note,
        )
        self._log(session.case_id, record)
        self.notify(UiNotice("saved", f"保存しました: {saved.path.name}", saved.path.name))

    # 記録 ----------------------------------------------------------------------
    def _log(self, case_id: str, record: LogRecord) -> bool:
        try:
            self.storage.append_log(case_id, record)
        except (OSError, StorageError) as error:
            self.notify(
                UiNotice(
                    "warning",
                    f"ログを記録できませんでした（{type(error).__name__}）: "
                    f"{record.kind} {record.file_path or record.note}",
                )
            )
            return False
        return True

    def _skip(
        self,
        session: Session,
        trigger: str,
        match: MatchResult | None,
        note: str,
        warn: bool = False,
    ) -> None:
        self.last_result = CaptureResult(
            KIND_SKIP, note, match.rule.name if match else "", match.label if match else ""
        )
        record = LogRecord(
            when=self.now(),
            kind=KIND_SKIP,
            mode=session.mode,
            trigger=trigger,
            rule_name=match.rule.name if match else "",
            label=match.label if match else "",
            step_name=session.step_name,
            note=note,
        )
        self._log(session.case_id, record)
        if warn:
            self.ws.beep_warning()
            self.notify(UiNotice("skipped", f"撮影しませんでした: {note}"))

    def _fail(
        self,
        session: Session,
        trigger: str,
        match: MatchResult,
        note: str,
        when: datetime | None = None,
    ) -> None:
        self.last_result = CaptureResult(KIND_FAIL, note, match.rule.name, match.label)
        record = LogRecord(
            when=when or self.now(),
            kind=KIND_FAIL,
            mode=session.mode,
            trigger=trigger,
            rule_name=match.rule.name,
            label=match.label,
            step_name=session.step_name,
            note=note,
        )
        self._log(session.case_id, record)
        self.ws.beep_warning()
        self.notify(UiNotice("failed", f"撮影に失敗しました: {note}"))

    # その他の要求 ----------------------------------------------------------------
    def _on_delete(self) -> None:
        last = self._last_saved
        if last is None:
            self.notify(UiNotice("warning", "削除できる画像がありません"))
            return
        try:
            self.storage.delete_image(last.saved)
        except (OSError, StorageError) as error:
            self.notify(UiNotice("warning", f"削除できませんでした: {type(error).__name__}"))
            return
        self._last_saved = None
        self._last_pixel_hash = None
        session = self.session.snapshot()
        record = LogRecord(
            when=self.now(),
            kind=KIND_DELETE,
            mode=session.mode,
            rule_name=last.rule_name,
            label=last.label,
            step_name=last.step_name,
            file_path=last.saved.rel_path,
            sha256=last.saved.sha256,
        )
        self._log(last.case_id, record)
        name = last.saved.path.name
        self.notify(UiNotice("deleted", f"削除しました: {name}", name))

    def _on_report(self, request: ReportRequest) -> None:
        try:
            path = generate_report(self.storage, request.case_id, request.day, self.now())
        except (ReportError, StorageError, OSError) as error:
            self.notify(UiNotice("warning", f"レポートを出力できませんでした: {error}"))
            return
        self.notify(UiNotice("report", f"レポートを出力しました: {path.name}", path=str(path)))

    def _on_mode_changed(self, request: ModeChangedRequest) -> None:
        if request.new_mode != MODE_AUTO:
            self._pending.clear()
        session = self.session.snapshot()
        self.ws.beep_ok()
        if not session.case_id:
            return
        record = LogRecord(
            when=self.now(),
            kind=KIND_MODE,
            mode=request.new_mode,
            note=f"{request.old_mode}→{request.new_mode}",
        )
        self._log(session.case_id, record)

    def _on_watcher_error(self, request: WatcherErrorRequest) -> None:
        session = self.session.snapshot()
        self.ws.beep_warning()
        self.notify(UiNotice("warning", request.note))
        if not session.case_id:
            return
        record = LogRecord(when=self.now(), kind=KIND_FAIL, mode=session.mode, note=request.note)
        self._log(session.case_id, record)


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
