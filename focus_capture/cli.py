"""AI エージェント向けの CLI（FC-DD-001 の F-009）。

起動方法:
  python -m focus_capture.cli windows [--process 名] [--title-regex 式] [--redact-title]
  python -m focus_capture.cli capture --case-id ID [--step 手順名] [--config 設定ファイル]
      (--hwnd N | --process 名 [--title-regex 式]) [--no-activate] [--redact-title]
  python -m focus_capture.cli report --case-id ID [--date YYYYMMDD] [--config 設定ファイル]

標準出力に UTF-8 の JSON を 1 つ出す。終了コードは 0=成功、1=スキップ、2=失敗、
3=引数・設定エラー（処理本体は oneshot.py）。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

from focus_capture.capture import Win32WindowSystem
from focus_capture.oneshot import (
    REASON_BUSY,
    REASON_CONFIG_ERROR,
    REASON_GUI_RUNNING,
    REASON_INVALID_ARGUMENT,
    STATUS_ERROR,
    Result,
    check_capture_arguments,
    exit_code,
    make_result,
    run_capture,
    run_report,
    run_windows,
)
from focus_capture.rules import ConfigError, load_config

CLI_MUTEX_NAME = "Local\\focus-capture-cli"
LOCK_TIMEOUT_MS = 10_000
COMMANDS = ("windows", "capture", "report")


class _ArgumentError(Exception):
    pass


class _LockError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class _Parser(argparse.ArgumentParser):
    """引数エラーで終了せず、例外にする（終了コード 3 と JSON で返すため）。"""

    def error(self, message: str) -> NoReturn:
        raise _ArgumentError(message)


class QuietWindowSystem(Win32WindowSystem):
    """AI の作業中に音を鳴らさない。"""

    def beep_warning(self) -> None:
        pass

    def beep_ok(self) -> None:
        pass


def _hwnd(text: str) -> int:
    try:
        value = int(text, 0)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"hwnd は整数で指定してください: {text}") from error
    if value <= 0:
        raise argparse.ArgumentTypeError("hwnd は 1 以上で指定してください")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="focus_capture.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    windows = sub.add_parser("windows", help="撮影できるウィンドウを一覧する")
    windows.add_argument("--process", help="プロセス名（大文字・小文字を区別しない）")
    windows.add_argument("--title-regex", help="タイトルに一致する正規表現")
    windows.add_argument(
        "--redact-title",
        action="store_true",
        help="タイトルを識別名（ルールに一致しなければ unknown）に置き換えて出力する",
    )
    windows.add_argument(
        "--config", type=Path, default=None, help="設定ファイル（--redact-title 用）"
    )

    capture = sub.add_parser("capture", help="ウィンドウを 1 枚撮影して保存する")
    capture.add_argument("--case-id", required=True, help="案件ID")
    capture.add_argument("--step", default="", help="手順名")
    capture.add_argument("--config", type=Path, default=None, help="設定ファイル")
    capture.add_argument("--hwnd", type=_hwnd, default=None, help="対象のウィンドウハンドル")
    capture.add_argument("--process", help="対象のプロセス名")
    capture.add_argument("--title-regex", help="対象のタイトルに一致する正規表現")
    capture.add_argument(
        "--no-activate",
        dest="activate",
        action="store_false",
        help="撮影の前に対象を前面に戻さない（screen 方式で前面になければスキップ）",
    )
    capture.add_argument(
        "--redact-title",
        action="store_true",
        help="複数一致の候補のタイトルを識別名に置き換える",
    )

    report = sub.add_parser("report", help="HTML レポートを出力する")
    report.add_argument("--case-id", required=True, help="案件ID")
    report.add_argument("--date", default=None, help="日付（YYYYMMDD。省略時は当日）")
    report.add_argument("--config", type=Path, default=None, help="設定ファイル")
    return parser


@contextmanager
def capture_lock(timeout_ms: int = LOCK_TIMEOUT_MS) -> Iterator[None]:
    """撮影の書き込みを 1 プロセスに保つ（FC-DS-001 の 3.2）。

    CLI 同士は名前付きミューテックスで直列にする。GUI 版が起動中なら撮影しない。
    撮影中は GUI 版と同じミューテックスも持ち、GUI 版の起動を待たせる。
    """
    import ctypes

    from focus_capture import winapi as w
    from focus_capture.app import MUTEX_NAME

    cli_mutex = w.CreateMutexW(None, False, CLI_MUTEX_NAME)
    if not cli_mutex:
        raise _LockError(REASON_BUSY, "排他制御を用意できません")
    gui_mutex = None
    try:
        waited = w.WaitForSingleObject(cli_mutex, timeout_ms)
        if waited not in (w.WAIT_OBJECT_0, w.WAIT_ABANDONED):
            raise _LockError(REASON_BUSY, "ほかの撮影が終わるのを待ちましたが、終わりませんでした")
        try:
            gui_mutex = w.CreateMutexW(None, False, MUTEX_NAME)
            if not gui_mutex:
                raise _LockError(REASON_BUSY, "排他制御を用意できません")
            if ctypes.get_last_error() == w.ERROR_ALREADY_EXISTS:
                raise _LockError(
                    REASON_GUI_RUNNING, "GUI 版が起動中です。GUI 版を終了してから撮影してください"
                )
            yield
        finally:
            if gui_mutex:
                w.CloseHandle(gui_mutex)
            w.ReleaseMutex(cli_mutex)
    finally:
        w.CloseHandle(cli_mutex)


def _execute(args: argparse.Namespace) -> Result:
    command: str = args.command
    if sys.platform != "win32":
        return make_result(command, STATUS_ERROR, "unsupported_platform", "Windows 専用です")
    if command == "capture":
        invalid = check_capture_arguments(args.case_id, args.hwnd, args.process, args.title_regex)
        if invalid is not None:
            return invalid
    elif command == "report":
        from datetime import datetime

        from focus_capture.storage import MAX_CASE_ID, sanitize

        if not sanitize(args.case_id, MAX_CASE_ID):
            return make_result(command, STATUS_ERROR, REASON_INVALID_ARGUMENT, "案件IDが空です")
        if args.date is not None:
            try:
                datetime.strptime(args.date, "%Y%m%d")
            except ValueError:
                return make_result(
                    command,
                    STATUS_ERROR,
                    REASON_INVALID_ARGUMENT,
                    "--date は YYYYMMDD で指定してください",
                )
    from focus_capture import app

    dpi_warning = app.set_dpi_awareness()  # 画面の座標を物理ピクセルにそろえる
    warnings = [dpi_warning] if dpi_warning else []
    ws = QuietWindowSystem()
    config = None
    if command != "windows" or args.redact_title:
        # `windows` は、タイトルを伏せ字にするとき（ルールが要る）だけ設定を読む。
        try:
            config_path, created = app.resolve_config(args.config)
            config = load_config(config_path)
        except ConfigError as error:
            return make_result(command, STATUS_ERROR, REASON_CONFIG_ERROR, str(error))
        if created:
            print(created, file=sys.stderr)
        warnings.extend(config.warnings)
    if command == "windows":
        redact_rules = config.rules if config is not None else None
        result = run_windows(ws, args.process, args.title_regex, redact_rules)
    else:
        assert config is not None
        if command == "report":
            result = run_report(config, args.case_id, args.date)
        else:
            try:
                with capture_lock():
                    result = run_capture(
                        ws,
                        config,
                        args.case_id,
                        args.step,
                        hwnd=args.hwnd,
                        process=args.process,
                        title_regex=args.title_regex,
                        activate=args.activate,
                        redact_title=args.redact_title,
                    )
            except _LockError as error:
                result = make_result(command, STATUS_ERROR, error.reason, error.message)
    result["warnings"] = [*warnings, *result["warnings"]]
    return result


def _use_utf8(stream: object) -> None:
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    _use_utf8(sys.stdout)
    _use_utf8(sys.stderr)
    command = args_list[0] if args_list and args_list[0] in COMMANDS else None
    try:
        args = build_parser().parse_args(args_list)
        result = _execute(args)
    except _ArgumentError as error:
        result = make_result(command, STATUS_ERROR, REASON_INVALID_ARGUMENT, str(error))
    except Exception as error:  # 想定外の例外でも JSON で返す
        result = make_result(
            command, STATUS_ERROR, "unexpected", f"想定外のエラー: {type(error).__name__}"
        )
    print(json.dumps(result, ensure_ascii=False))
    return exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
