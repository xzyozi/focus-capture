"""起動・終了（FC-DD-001 の F-001）。

起動方法: python -m focus_capture.app [--config 設定ファイル]
--config を省略すると ~/.focus-capture/config.toml を使い、なければ雛形から作る。
"""

from __future__ import annotations

import argparse
import ctypes
import queue
import signal
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from focus_capture import winapi as w
from focus_capture.capture import Win32WindowSystem
from focus_capture.rules import ConfigError, load_config, prepare_work_dir
from focus_capture.storage import MODES, Storage
from focus_capture.watcher import Watcher
from focus_capture.worker import (
    CaptureWorker,
    DeleteLastRequest,
    ModeChangedRequest,
    ReportRequest,
    Request,
    SessionState,
    StopRequest,
    TriggerEvent,
    UiNotice,
    WatcherErrorRequest,
)

MUTEX_NAME = "Local\\focus-capture"
CONFIG_TEMPLATE = Path(__file__).with_name("config.toml")
WORK_DIR_NAME = ".focus-capture"
JOIN_TIMEOUT = 3.0
SIGNAL_POLL_MS = 100


def set_dpi_awareness() -> str | None:
    if w.SetProcessDpiAwarenessContext(w.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
        return None
    return "高DPIの設定に失敗しました。画像の範囲がずれる場合があります"


def _show_error(message: str) -> None:
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    messagebox.showerror("focus-capture", message, parent=root)
    root.destroy()


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="focus_capture", description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"設定ファイル（省略時は ~/{WORK_DIR_NAME}/config.toml。なければ作る）",
    )
    return parser.parse_args(argv)


def resolve_config(path: Path | None) -> tuple[Path, str | None]:
    """設定ファイルのパスと、作業ディレクトリを作った場合の通知を返す。"""
    if path is not None:
        return path, None
    work_dir = Path.home() / WORK_DIR_NAME
    config_path, created = prepare_work_dir(work_dir, CONFIG_TEMPLATE)
    if not created:
        return config_path, None
    return config_path, f"設定ファイルを作成しました: {config_path}"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    dpi_warning = set_dpi_awareness()  # tkinter を初期化する前に行う

    mutex = w.CreateMutexW(None, False, MUTEX_NAME)
    if not mutex:
        _show_error("ミューテックス作成に失敗しました")
        return 1
    if ctypes.get_last_error() == w.ERROR_ALREADY_EXISTS:
        _show_error("既に起動しています")
        w.CloseHandle(mutex)
        return 1

    mutex_closed = False

    def close_mutex() -> None:
        nonlocal mutex_closed
        if not mutex_closed:
            mutex_closed = True
            w.CloseHandle(mutex)

    watcher: Watcher | None = None
    worker_thread: threading.Thread | None = None
    requests: queue.Queue[Request] = queue.Queue()
    stop_requested = False
    closing = False

    def _signal_handler(signum: int, frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    try:
        try:
            config_path, created_notice = resolve_config(args.config)
            config = load_config(config_path)
        except ConfigError as error:
            _show_error(str(error))
            return 1

        if stop_requested:
            return 0

        import tkinter as tk

        from focus_capture.ui import Bar, BarActions

        storage = Storage(Path(config.settings.save_root))
        session = SessionState()
        notices: queue.Queue[UiNotice] = queue.Queue()
        root = tk.Tk()

        def notify(notice: UiNotice) -> None:
            notices.put(notice)
            try:
                root.event_generate("<<WorkerNotice>>", when="tail")
            except (RuntimeError, tk.TclError):
                pass  # バーの終了中は通知をキューに残す

        def drain() -> list[UiNotice]:
            items: list[UiNotice] = []
            while True:
                try:
                    items.append(notices.get_nowait())
                except queue.Empty:
                    return items

        watcher = Watcher(
            config.settings.hotkey.modifiers,
            config.settings.hotkey.vk,
            config.triggers_in_use,
            emit=lambda kind, hwnd, at: requests.put(TriggerEvent(kind, hwnd, at)),
            on_error=lambda note: requests.put(WatcherErrorRequest(note)),
        )

        def change_mode(old_mode: str, new_mode: str, case_id: str, step_name: str) -> None:
            session.update(mode=new_mode, case_id=case_id, step_name=step_name)
            assert watcher is not None
            watcher.set_mode(MODES.index(new_mode))
            requests.put(ModeChangedRequest(old_mode, new_mode))

        actions = BarActions(
            change_mode=change_mode,
            change_step=lambda step: session.update(step_name=step),
            capture=watcher.request_button,
            delete_last=lambda: requests.put(DeleteLastRequest()),
            request_report=lambda case_id, day: requests.put(ReportRequest(case_id, day)),
            drain_notices=drain,
        )
        bar = Bar(root, storage, actions)
        root.update_idletasks()
        try:
            frame = int(root.wm_frame(), 16)
            w.SetWindowDisplayAffinity(frame, w.WDA_EXCLUDEFROMCAPTURE)
        except (ValueError, OSError):
            pass

        worker = CaptureWorker(config, storage, session, requests, notify, Win32WindowSystem())
        worker_thread = threading.Thread(target=worker.run, name="capture-worker", daemon=False)
        worker_thread.start()
        watcher.start()

        messages = [m for m in (created_notice, dpi_warning, *config.warnings) if m]
        bar.show_status("\n".join(messages) if messages else "停止中です。案件IDを入力してください")

        poll_id: str | None = None

        def on_close() -> None:
            nonlocal closing, poll_id
            if closing:
                return
            closing = True
            if poll_id is not None:
                try:
                    root.after_cancel(poll_id)
                except tk.TclError:
                    pass
                poll_id = None
            if watcher is not None:
                watcher.stop(JOIN_TIMEOUT)
            requests.put(StopRequest())
            deadline = time.monotonic() + JOIN_TIMEOUT
            while (
                worker_thread is not None
                and worker_thread.is_alive()
                and time.monotonic() < deadline
            ):
                root.update_idletasks()  # 終了中の再操作を防ぎつつ描画だけ更新する
                worker_thread.join(0.05)
            root.destroy()

        def poll_stop() -> None:
            nonlocal poll_id
            poll_id = None
            if closing:
                return
            if stop_requested:
                on_close()
                return
            poll_id = root.after(SIGNAL_POLL_MS, poll_stop)

        root.protocol("WM_DELETE_WINDOW", on_close)
        if stop_requested:
            on_close()
            return 0
        poll_id = root.after(SIGNAL_POLL_MS, poll_stop)
        root.mainloop()
        return 0
    finally:
        if watcher is not None:
            watcher.stop(JOIN_TIMEOUT)
        if worker_thread is not None and worker_thread.is_alive():
            requests.put(StopRequest())
            worker_thread.join(JOIN_TIMEOUT)
        close_mutex()


if __name__ == "__main__":
    sys.exit(main())
