"""撮影ワーカーと要求・共有状態 DTO（FC-DD-001 の F-005）。

撮影処理（`capture.py`）とは独立に、キューからの要求取り出し、待ち時間・
最短間隔・重複の管理、保存・ログ・レポート出力の制御を担当する。
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import TypeAlias

from focus_capture import pngwriter
from focus_capture.capture import (
    CaptureFailed,
    CaptureSkip,
    WindowSystem,
    error_note,
    take_picture,
)
from focus_capture.report import ReportError, generate_report
from focus_capture.rules import (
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

NOTE_NOT_TARGET = "対象外"
NOTE_MIN_INTERVAL = "最短間隔"
NOTE_DUPLICATE = "重複"

# 撮影要求キューの要求（FC-DD-001 の 2.3）--------------------------------------


@dataclass(frozen=True)
class TriggerEvent:
    kind: str
    hwnd: int
    at: float
    activate: bool = (
        True  # False なら、`button`・`cli` でも対象を前面に戻さない（FC-DD-001 の F-015）
    )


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


Request: TypeAlias = (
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


# 撮影ワーカー ------------------------------------------------------------------


@dataclass
class _Pending:
    deadline: float
    event: TriggerEvent
    rule_name: str


@dataclass(frozen=True)
class CaptureResult:
    """直前の撮影要求の結果。CLI（FC-DD-001 の F-015）が結果の JSON を作るために読む。"""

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
        self._last_pixel_scope: tuple[str, date] | None = None
        self._last_saved_at: float | None = None
        self.last_result: CaptureResult | None = None

    # ループ ------------------------------------------------------------------
    def run(self) -> None:
        while True:
            timeout = self._next_timeout()
            try:
                request = self.requests.get(timeout=timeout)
            except queue.Empty:
                self._run_due()
                continue
            if isinstance(request, StopRequest):
                return
            try:
                self.handle(request)
            except Exception as error:  # ワーカーは想定外の例外でも止めない
                self.notify(UiNotice("failed", f"処理に失敗しました: {type(error).__name__}"))
            self._run_due()

    def _run_due(self) -> None:
        try:
            self.process_due()
        except Exception as error:  # 遅延撮影で想定外の例外が起きてもループを止めない
            self.notify(UiNotice("failed", f"処理に失敗しました: {type(error).__name__}"))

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
            try:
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
            except Exception as error:  # 1件の想定外例外で残りの期限到来アイテムやループを止めない
                self.notify(UiNotice("failed", f"処理に失敗しました: {type(error).__name__}"))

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
        self._capture(event.kind, info, match, session, activate=event.activate)

    def _capture(
        self,
        trigger: str,
        info: WindowInfo,
        match: MatchResult,
        session: Session,
        activate: bool = True,
    ) -> None:
        rule = match.rule
        warn = trigger in MANUAL_TRIGGERS
        if (
            activate
            and trigger in (TRIGGER_BUTTON, TRIGGER_CLI)
            and not self.ws.is_minimized(info.hwnd)
        ):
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
        when = self.now()
        scope = (session.case_id, when.date())
        if scope == self._last_pixel_scope and image.pixel_hash == self._last_pixel_hash:
            self._skip(session, trigger, match, NOTE_DUPLICATE, warn=warn)
            return
        rendered = image
        if self.config.settings.burn_in:
            text = f"{when:%Y-%m-%d %H:%M:%S} {rule.name} {match.label}"
            try:
                rendered = self.ws.burn_in(image, text, info.hwnd)
            except OSError as error:
                self._fail(session, trigger, match, error_note(error), when=when)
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
        self._last_pixel_scope = scope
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
        self._last_pixel_scope = None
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
