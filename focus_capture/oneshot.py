"""AI エージェント向けの 1 回撮影の処理本体（FC-DD-001 の F-009）。

CLI（`cli.py`）はこのモジュールの関数を呼び、引数の解釈と出力だけを行う。
MCP サーバーなど別の入口からも、同じ関数を直接呼べる。
結果は JSON にできる dict で返し、成功・スキップ・失敗のどれでも同じキーを持つ。
Win32 API は読み込まない（Windows 以外でもテストできる）。
"""

from __future__ import annotations

import queue
import re
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol

from focus_capture.capture import NOTE_BLANK, NOTE_MINIMIZED, NOTE_NOT_FOREGROUND, WindowSystem
from focus_capture.report import ReportError, generate_report, select_items
from focus_capture.rules import TRIGGER_CLI, Config, Rule, WindowInfo, match_rule
from focus_capture.storage import (
    KIND_CAPTURE,
    KIND_FAIL,
    MODE_MANUAL,
    UNKNOWN_LABEL,
    Storage,
    StorageError,
)
from focus_capture.worker import (
    NOTE_DUPLICATE,
    NOTE_MIN_INTERVAL,
    NOTE_NOT_TARGET,
    CaptureWorker,
    SessionState,
    TriggerEvent,
    UiNotice,
)

Result = dict[str, Any]

STATUS_OK = "ok"
STATUS_SAVED = "saved"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"
STATUS_ERROR = "error"

EXIT_CODES = {
    STATUS_OK: 0,
    STATUS_SAVED: 0,
    STATUS_SKIPPED: 1,
    STATUS_FAILED: 2,
    STATUS_ERROR: 3,
}

REASON_INVALID_ARGUMENT = "invalid_argument"
REASON_CONFIG_ERROR = "config_error"
REASON_NOT_FOUND = "not_found"
REASON_AMBIGUOUS = "ambiguous"
REASON_GUI_RUNNING = "gui_running"
REASON_BUSY = "busy"

_NOTE_REASONS = {
    NOTE_MINIMIZED: "minimized",
    NOTE_NOT_FOREGROUND: "not_foreground",
    NOTE_BLANK: "blank",
    NOTE_NOT_TARGET: "not_target",
    NOTE_DUPLICATE: "duplicate",
    NOTE_MIN_INTERVAL: "min_interval",
}

# サブコマンドごとの結果のキー。どの status でも、このキーが全部そろう。
_DEFAULTS: dict[str, Result] = {
    "windows": {"windows": []},
    "capture": {
        "path": None,
        "rule": None,
        "label": None,
        "note": "",
        "candidates": [],
    },
    "report": {"path": None, "items": 0},
}


class WindowLister(WindowSystem, Protocol):
    def list_windows(self) -> list[WindowInfo]: ...


def make_result(
    command: str | None, status: str, reason: str | None = None, message: str = "", **extra: Any
) -> Result:
    result: Result = {"status": status, "reason": reason, "message": message}
    for key, value in _DEFAULTS.get(command or "", {}).items():
        result[key] = list(value) if isinstance(value, list) else value
    result["warnings"] = []
    result.update(extra)
    return result


def exit_code(result: Result) -> int:
    return EXIT_CODES.get(str(result["status"]), EXIT_CODES[STATUS_ERROR])


# windows ---------------------------------------------------------------------


def window_entry(
    ws: WindowSystem, info: WindowInfo, redact_rules: tuple[Rule, ...] | None = None
) -> Result:
    """一覧の 1 件。`redact_rules` を渡すと、タイトルを識別名に置き換える（FC-DD-001 の F-015）。

    ルールに一致すれば識別名（`label`）を、一致しなければ `unknown` を返す。
    """
    title = info.title
    if redact_rules is not None:
        match = match_rule(redact_rules, info)
        title = match.label if match else UNKNOWN_LABEL
    return {
        "hwnd": info.hwnd,
        "pid": info.pid,
        "process": info.process_name,
        "class": info.class_name,
        "title": title,
        "minimized": ws.is_minimized(info.hwnd),
    }


def find_windows(
    ws: WindowLister, process: str | None = None, title_regex: str | None = None
) -> list[WindowInfo]:
    """条件に一致するウィンドウを、前面に近い順に返す。正規表現が不正なら `re.error`。"""
    pattern = re.compile(title_regex) if title_regex else None
    found: list[WindowInfo] = []
    for info in ws.list_windows():
        if process and process.casefold() != info.process_name.casefold():
            continue
        if pattern is not None and pattern.search(info.title) is None:
            continue
        found.append(info)
    return found


def run_windows(
    ws: WindowLister,
    process: str | None = None,
    title_regex: str | None = None,
    redact_rules: tuple[Rule, ...] | None = None,
) -> Result:
    """ウィンドウを一覧する。絞り込み（`title_regex`）は、伏せ字にする前の実際のタイトルに行う。"""
    try:
        infos = find_windows(ws, process, title_regex)
    except re.error as error:
        return make_result(
            "windows", STATUS_ERROR, REASON_INVALID_ARGUMENT, f"title-regex が不正です: {error}"
        )
    except OSError as error:
        return make_result(
            "windows", STATUS_FAILED, "list_failed", f"一覧を取得できません: {type(error).__name__}"
        )
    return make_result(
        "windows",
        STATUS_OK,
        windows=[window_entry(ws, info, redact_rules) for info in infos],
    )


# capture ---------------------------------------------------------------------


def check_capture_arguments(
    case_id: str, hwnd: int | None, process: str | None, title_regex: str | None
) -> Result | None:
    """引数の組み合わせを調べる。問題があれば結果（dict）を返す。ロックを取る前に呼ぶ。"""
    try:
        Storage.case_folder(case_id)
    except StorageError as error:
        return make_result("capture", STATUS_ERROR, REASON_INVALID_ARGUMENT, str(error))
    by_search = bool(process or title_regex)
    if (hwnd is None) == (not by_search):
        return make_result(
            "capture",
            STATUS_ERROR,
            REASON_INVALID_ARGUMENT,
            "対象は --hwnd か、--process / --title-regex のどちらか一方で指定してください",
        )
    if title_regex:
        try:
            re.compile(title_regex)
        except re.error as error:
            return make_result(
                "capture", STATUS_ERROR, REASON_INVALID_ARGUMENT, f"title-regex が不正です: {error}"
            )
    return None


def _resolve_target(
    ws: WindowLister,
    hwnd: int | None,
    process: str | None,
    title_regex: str | None,
    redact_rules: tuple[Rule, ...] | None = None,
) -> WindowInfo | Result:
    """撮影対象を 1 つに決める。決められないときは結果（dict）を返す。"""
    if hwnd is not None:
        info = ws.get_window_info(hwnd)
        if info is None:
            return make_result(
                "capture", STATUS_SKIPPED, REASON_NOT_FOUND, f"hwnd {hwnd} のウィンドウがありません"
            )
        return info
    matches = find_windows(ws, process, title_regex)
    if not matches:
        return make_result(
            "capture", STATUS_SKIPPED, REASON_NOT_FOUND, "条件に一致するウィンドウがありません"
        )
    if len(matches) > 1:
        return make_result(
            "capture",
            STATUS_ERROR,
            REASON_AMBIGUOUS,
            f"{len(matches)} 件のウィンドウが一致しました。--hwnd で指定してください",
            candidates=[window_entry(ws, info, redact_rules) for info in matches],
        )
    return matches[0]


def run_capture(
    ws: WindowLister,
    config: Config,
    case_id: str,
    step_name: str = "",
    *,
    hwnd: int | None = None,
    process: str | None = None,
    title_regex: str | None = None,
    activate: bool = True,
    redact_title: bool = False,
    now: Callable[[], datetime] = datetime.now,
) -> Result:
    """指定したウィンドウを 1 枚撮影して保存する（`cli` トリガーの手動撮影）。

    `activate` が偽なら、撮影前に対象を前面に戻さない（`screen` 方式で前面になければスキップ）。
    `redact_title` が真なら、複数一致の候補のタイトルを識別名に置き換える。
    """
    invalid = check_capture_arguments(case_id, hwnd, process, title_regex)
    if invalid is not None:
        return invalid
    storage = Storage(Path(config.settings.save_root))
    redact_rules = config.rules if redact_title else None
    try:
        target = _resolve_target(ws, hwnd, process, title_regex, redact_rules)
    except Exception as error:  # 想定外の例外でも、結果は JSON で返す
        return make_result(
            "capture", STATUS_FAILED, "unexpected", f"想定外のエラー: {type(error).__name__}"
        )
    if not isinstance(target, WindowInfo):
        return target
    session = SessionState()
    session.update(mode=MODE_MANUAL, case_id=case_id, step_name=step_name)
    notices: list[UiNotice] = []
    worker = CaptureWorker(config, storage, session, queue.Queue(), notices.append, ws, now=now)
    try:
        worker.handle(TriggerEvent(TRIGGER_CLI, target.hwnd, time.monotonic(), activate))
    except Exception as error:  # 想定外の例外でも、結果は JSON で返す
        return make_result(
            "capture", STATUS_FAILED, "unexpected", f"想定外のエラー: {type(error).__name__}"
        )
    warnings = [notice.message for notice in notices if notice.kind == "warning"]
    outcome = worker.last_result
    if outcome is None:
        result = make_result("capture", STATUS_SKIPPED, "not_target", "撮影対象になりません")
    elif outcome.kind == KIND_CAPTURE:
        assert outcome.path is not None
        result = make_result(
            "capture", STATUS_SAVED, path=str(outcome.path.absolute()), note=outcome.note
        )
    else:
        failed = outcome.kind == KIND_FAIL
        reason = _NOTE_REASONS.get(outcome.note, "capture_failed" if failed else "skipped")
        result = make_result(
            "capture",
            STATUS_FAILED if failed else STATUS_SKIPPED,
            reason,
            outcome.note,
            note=outcome.note,
        )
    if outcome is not None:
        result["rule"] = outcome.rule_name or None
        result["label"] = outcome.label or None
    result["warnings"] = warnings
    return result


# report ----------------------------------------------------------------------


def run_report(
    config: Config,
    case_id: str,
    date_text: str | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> Result:
    """指定した案件ID・日付（YYYYMMDD、省略時は当日）の HTML レポートを出力する。"""
    storage = Storage(Path(config.settings.save_root))
    try:
        storage.case_folder(case_id)
    except StorageError as error:
        return make_result("report", STATUS_ERROR, REASON_INVALID_ARGUMENT, str(error))
    moment = now()
    day: date = moment.date()
    if date_text is not None:
        try:
            day = datetime.strptime(date_text, "%Y%m%d").date()
        except ValueError:
            return make_result(
                "report",
                STATUS_ERROR,
                REASON_INVALID_ARGUMENT,
                "--date は YYYYMMDD で指定してください",
            )
    try:
        path = generate_report(storage, case_id, day, moment)
        items = len(select_items(storage.read_log(case_id, day)))
    except ReportError as error:
        return make_result("report", STATUS_FAILED, "report_failed", str(error))
    except (StorageError, OSError) as error:
        return make_result(
            "report",
            STATUS_FAILED,
            "report_failed",
            f"レポートを出力できません: {type(error).__name__}",
        )
    return make_result("report", STATUS_SAVED, path=str(path.absolute()), items=items)
