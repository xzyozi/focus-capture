"""イベント監視（FC-DD-001 の F-004）。

専用スレッドでメッセージループを回し、モードに応じてフックとホットキーを設置・解除する。
コールバックは撮影要求を積むだけにして、すぐに戻る。キーの値は外へ渡さない。
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections.abc import Callable
from typing import Any

from focus_capture import winapi as w

MODE_STOP = 0
MODE_MANUAL = 1
MODE_AUTO = 2

HOTKEY_ID = 1
WM_SET_MODE = w.WM_APP + 1
WM_CAPTURE_BUTTON = w.WM_APP + 2

# フックのコールバックは、ガベージコレクションで解放されないようモジュール変数で保持する。
_win_event_proc: Any = None
_keyboard_proc: Any = None
_mouse_proc: Any = None

Emit = Callable[[str, int, float], None]


class Watcher:
    def __init__(
        self,
        hotkey_modifiers: int,
        hotkey_vk: int,
        triggers_in_use: frozenset[str],
        emit: Emit,
        on_error: Callable[[str], None],
    ) -> None:
        self._hotkey = (hotkey_modifiers | w.MOD_NOREPEAT, hotkey_vk)
        self._triggers = triggers_in_use
        self._emit = emit
        self._on_error = on_error
        self._thread = threading.Thread(target=self._run, name="watcher", daemon=False)
        self._ready = threading.Event()
        self._stopped = threading.Event()  # 追加: スレッド終了確認用イベント
        self._thread_id = 0
        self._hotkey_registered = False
        self._foreground_hook: int | None = None
        self._name_hook: int | None = None
        self._emit_focus = False
        # 自プロセス以外で最後に前面になったウィンドウ（撮影ボタンの対象）。
        self._last_foreign = 0
        self._keyboard_hook: int | None = None
        self._mouse_hook: int | None = None
        self._keys_down: set[int] = set()

    # 公開 ----------------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(5):
            raise RuntimeError("イベント監視スレッドが起動しません")

    def set_mode(self, mode: int) -> None:
        w.PostThreadMessageW(self._thread_id, WM_SET_MODE, mode, 0)

    def request_button(self) -> None:
        """撮影ボタン。バーの前に前面にあったウィンドウを対象に `button` を積む。"""
        w.PostThreadMessageW(self._thread_id, WM_CAPTURE_BUTTON, 0, 0)

    def stop(self, timeout: float = 3.0) -> None:
        if self._thread.ident is None:
            return
        if self._thread_id:
            w.PostThreadMessageW(self._thread_id, w.WM_QUIT, 0, 0)
        deadline = time.monotonic() + max(0.0, timeout)
        # _stopped イベントがセットされるまで待機（メッセージループの break を確実に待つ）
        self._stopped.wait(max(0.0, deadline - time.monotonic()))
        self._thread.join(max(0.0, deadline - time.monotonic()))

    # スレッド ------------------------------------------------------------------
    def _run(self) -> None:
        global _win_event_proc, _keyboard_proc, _mouse_proc
        _win_event_proc = w.WINEVENTPROC(self._on_win_event)
        _keyboard_proc = w.HOOKPROC(self._on_keyboard)
        _mouse_proc = w.HOOKPROC(self._on_mouse)
        message = w.MSG()
        # メッセージキューを作ってから、スレッドIDを公開する。
        w.PeekMessageW(ctypes.byref(message), None, 0, 0, w.PM_NOREMOVE)
        self._thread_id = int(w.GetCurrentThreadId())
        # 前面の切り替えは、撮影ボタンの対象を覚えるため起動中は常に監視する。
        self._foreground_hook = self._set_event_hook(None, True, w.EVENT_SYSTEM_FOREGROUND)
        self._ready.set()
        try:
            while True:
                result = w.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0 or result == -1:
                    break
                if not message.hWnd and message.message == WM_SET_MODE:
                    self._apply_mode(int(message.wParam))
                elif not message.hWnd and message.message == WM_CAPTURE_BUTTON:
                    self._emit("button", self._last_foreign, time.monotonic())
                elif message.message == w.WM_HOTKEY and message.wParam == HOTKEY_ID:
                    self._emit("hotkey", self._foreground(), time.monotonic())
                else:
                    w.TranslateMessage(ctypes.byref(message))
                    w.DispatchMessageW(ctypes.byref(message))
        finally:
            self._apply_mode(MODE_STOP)
            self._foreground_hook = self._set_event_hook(
                self._foreground_hook, False, w.EVENT_SYSTEM_FOREGROUND
            )
            self._stopped.set()  # 追加: スレッド終了を通知

    def _apply_mode(self, mode: int) -> None:
        """モードに合わせてフックとホットキーを設置・解除する（FC-DD-001 の F-004 の表）。"""
        want_hotkey = mode in (MODE_MANUAL, MODE_AUTO)
        auto = mode == MODE_AUTO
        self._emit_focus = auto and "focus" in self._triggers
        want_title = auto and "title_change" in self._triggers
        want_keyboard = auto and bool(self._triggers & {"enter", "save"})
        want_mouse = auto and "click" in self._triggers
        self._set_hotkey(want_hotkey)
        self._name_hook = self._set_event_hook(
            self._name_hook, want_title, w.EVENT_OBJECT_NAMECHANGE
        )
        self._keyboard_hook = self._set_hook(
            self._keyboard_hook, want_keyboard, w.WH_KEYBOARD_LL, _keyboard_proc, "キーボード"
        )
        self._mouse_hook = self._set_hook(
            self._mouse_hook, want_mouse, w.WH_MOUSE_LL, _mouse_proc, "マウス"
        )
        if not want_keyboard:
            self._keys_down.clear()

    def _set_hotkey(self, enabled: bool) -> None:
        if enabled and not self._hotkey_registered:
            modifiers, vk = self._hotkey
            if w.RegisterHotKey(None, HOTKEY_ID, modifiers, vk):
                self._hotkey_registered = True
            else:
                self._on_error("ホットキー登録エラー")
        elif not enabled and self._hotkey_registered:
            w.UnregisterHotKey(None, HOTKEY_ID)
            self._hotkey_registered = False

    def _set_event_hook(self, current: int | None, enabled: bool, event: int) -> int | None:
        if enabled and current is None:
            flags = w.WINEVENT_OUTOFCONTEXT | w.WINEVENT_SKIPOWNPROCESS
            hook = w.SetWinEventHook(event, event, None, _win_event_proc, 0, 0, flags)
            if not hook:
                self._on_error("フック設置エラー")
                return None
            return int(hook)
        if not enabled and current is not None:
            w.UnhookWinEvent(current)
            return None
        return current

    def _set_hook(
        self, current: int | None, enabled: bool, kind: int, proc: Any, name: str
    ) -> int | None:
        if enabled and current is None:
            hook = w.SetWindowsHookExW(kind, proc, w.GetModuleHandleW(None), 0)
            if not hook:
                self._on_error("フック設置エラー")
                return None
            return int(hook)
        if not enabled and current is not None:
            w.UnhookWindowsHookEx(current)
            return None
        return current

    # コールバック ----------------------------------------------------------------
    @staticmethod
    def _foreground() -> int:
        hwnd = w.GetForegroundWindow()
        return int(hwnd) if hwnd else 0

    def _on_win_event(
        self,
        _hook: int,
        event: int,
        hwnd: int | None,
        id_object: int,
        id_child: int,
        _thread: int,
        _time: int,
    ) -> None:
        try:
            if not hwnd:
                return
            if event == w.EVENT_SYSTEM_FOREGROUND:
                # WINEVENT_SKIPOWNPROCESS のため、バーが前面になっても届かない。
                self._last_foreign = int(hwnd)
                if self._emit_focus:
                    self._emit("focus", int(hwnd), time.monotonic())
            elif (
                event == w.EVENT_OBJECT_NAMECHANGE
                and id_object == w.OBJID_WINDOW
                and id_child == w.CHILDID_SELF
                and w.GetAncestor(hwnd, w.GA_ROOT) == hwnd
            ):
                self._emit("title_change", int(hwnd), time.monotonic())
        except Exception as error:  # コールバックから例外を外へ出さない
            self._on_error(f"WinEventコールバックエラー: {type(error).__name__}")

    def _on_keyboard(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code == w.HC_ACTION:
                info = ctypes.cast(lparam, ctypes.POINTER(w.KBDLLHOOKSTRUCT)).contents
                vk = int(info.vkCode)
                if wparam in (w.WM_KEYDOWN, w.WM_SYSKEYDOWN):
                    repeated = vk in self._keys_down
                    self._keys_down.add(vk)
                    if not repeated:
                        self._on_key_down(vk)
                elif wparam in (w.WM_KEYUP, w.WM_SYSKEYUP):
                    self._keys_down.discard(vk)
        except Exception as error:  # コールバックから例外を外へ出さない
            self._on_error(f"キーボードフックエラー: {type(error).__name__}")
        return int(w.CallNextHookEx(None, code, wparam, lparam))

    def _on_key_down(self, vk: int) -> None:
        if vk == w.VK_RETURN and "enter" in self._triggers:
            self._emit("enter", self._foreground(), time.monotonic())
        elif vk == w.VK_S and "save" in self._triggers:
            ctrl = w.GetAsyncKeyState(w.VK_CONTROL) & 0x8000
            alt = w.GetAsyncKeyState(w.VK_MENU) & 0x8000
            if ctrl and not alt:
                self._emit("save", self._foreground(), time.monotonic())

    def _on_mouse(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code == w.HC_ACTION and wparam == w.WM_LBUTTONUP:
                self._emit("click", self._foreground(), time.monotonic())
        except Exception as error:  # コールバックから例外を外へ出さない
            self._on_error(f"マウスフックエラー: {type(error).__name__}")
        return int(w.CallNextHookEx(None, code, wparam, lparam))
