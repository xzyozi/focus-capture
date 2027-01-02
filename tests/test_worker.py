"""撮影ワーカーのテスト（FC-TEST-001 の TC-007〜TC-012、TC-019）。

撮影は偽物の WindowSystem に、時計は差し替え可能な関数に置き換える。
"""

from __future__ import annotations

import hashlib
import queue
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from focus_capture.capture import Image, make_image
from focus_capture.rules import WindowInfo, parse_config
from focus_capture.storage import MODE_AUTO, MODE_MANUAL, MODE_STOP, Storage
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

CONFIG = """
[settings]
save_root = "/evidence"
min_interval_ms = 2000

[[target]]
name = "Term"
process = "term.exe"
label_regex = '^(?P<label>[^ ]+) - Term'
triggers = ["focus", "enter", "click"]
capture = "printwindow"
delay_ms = 1000

[[target]]
name = "Book"
process = "book.exe"
triggers = ["focus", "save"]
capture = "auto"
"""

TERM = 100
BOOK = 200
OTHER = 300
OWN = 400


class FakeWindows:
    own_pid = 4

    def __init__(self) -> None:
        self.windows = {
            TERM: WindowInfo(TERM, 1, "term.exe", "T", "host01 - Term"),
            BOOK: WindowInfo(BOOK, 2, "book.exe", "B", "Book1"),
            OTHER: WindowInfo(OTHER, 3, "notepad.exe", "N", "memo"),
            OWN: WindowInfo(OWN, 4, "python.exe", "Tk", "focus-capture"),
        }
        self.content = {TERM: 1, BOOK: 2}
        self.blank_printwindow: set[int] = set()
        self.foreground = TERM
        self.minimized: set[int] = set()
        self.grabs: list[tuple[str, int]] = []
        self.beeps: list[str] = []
        self.activated: list[int] = []
        self.burns: list[str] = []

    def activate(self, hwnd: int) -> None:
        self.activated.append(hwnd)
        self.foreground = hwnd

    def get_window_info(self, hwnd: int) -> WindowInfo | None:
        return self.windows.get(hwnd)

    def is_minimized(self, hwnd: int) -> bool:
        return hwnd in self.minimized

    def is_foreground(self, hwnd: int) -> bool:
        return hwnd == self.foreground

    def _image(self, hwnd: int, blank: bool) -> Image:
        if blank:
            return make_image(4, 4, b"\x00\x00\x00\xff" * 16)
        seed = self.content.get(hwnd, 0)
        pixels = b"".join(bytes((i * seed % 256, i, seed, 255)) for i in range(16))
        return make_image(4, 4, pixels)

    def grab_printwindow(self, hwnd: int) -> Image:
        self.grabs.append(("printwindow", hwnd))
        return self._image(hwnd, hwnd in self.blank_printwindow)

    def grab_screen(self, hwnd: int) -> Image:
        self.grabs.append(("screen", hwnd))
        return self._image(hwnd, False)

    def burn_in(self, image: Image, text: str, hwnd: int) -> Image:
        self.burns.append(text)
        mark = hashlib.sha256(text.encode()).digest()[:4]
        return Image(image.width, image.height, mark + image.pixels[4:], image.pixel_hash)

    def beep_warning(self) -> None:
        self.beeps.append("warning")

    def beep_ok(self) -> None:
        self.beeps.append("ok")


class WorkerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = parse_config(CONFIG)
        self.storage = Storage(self.root)
        self.session = SessionState()
        self.ws = FakeWindows()
        self.notices: list[UiNotice] = []
        self.time = 1000.0
        self.wall = datetime(2026, 12, 1, 9, 0, 0)
        self.requests: queue.Queue[Request] = queue.Queue()
        self.worker = CaptureWorker(
            self.config,
            self.storage,
            self.session,
            self.requests,
            self.notices.append,
            self.ws,
            clock=lambda: self.time,
            now=lambda: self.wall,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def set_mode(self, mode: str, case_id: str = "CASE") -> None:
        old = self.session.snapshot().mode
        self.session.update(mode=mode, case_id=case_id)
        self.worker.handle(ModeChangedRequest(old, mode))

    def advance(self, seconds: float) -> None:
        self.time += seconds
        self.wall += timedelta(seconds=seconds)
        self.worker.process_due()

    def send(self, kind: str, hwnd: int) -> None:
        self.worker.handle(TriggerEvent(kind, hwnd, self.time))

    def rows(self, kind: str | None = None) -> list[dict[str, str]]:
        log = self.storage.log_path("CASE", self.wall.date())
        if not log.exists():
            return []
        rows = self.storage.read_log("CASE", self.wall.date())
        return [row for row in rows if kind is None or row["種別"] == kind]

    def images(self) -> list[Path]:
        return sorted(self.root.rglob("*.png"))


class ButtonTest(WorkerTestCase):  # TC-026
    def test_stop_ignores_button(self) -> None:
        self.send("button", TERM)
        self.assertEqual(self.images(), [])
        self.assertEqual(self.ws.activated, [])

    def test_button_activates_target_and_captures_in_manual(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.foreground = OWN
        self.send("button", TERM)
        self.assertEqual(self.ws.activated, [TERM])
        self.assertEqual(len(self.images()), 1)
        self.assertEqual(self.rows("撮影")[0]["トリガー"], "button")

    def test_button_is_not_limited_by_min_interval(self) -> None:
        self.set_mode(MODE_AUTO)
        self.send("button", TERM)
        self.ws.content[TERM] = 9
        self.advance(0.5)
        self.send("button", TERM)
        self.assertEqual(len(self.images()), 2)

    def test_button_screen_method_succeeds_after_activation(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.foreground = OWN
        self.ws.blank_printwindow.add(BOOK)
        self.send("button", BOOK)
        self.assertEqual(self.ws.grabs, [("printwindow", BOOK), ("screen", BOOK)])
        self.assertEqual(len(self.images()), 1)

    def test_button_without_foreground_window_warns(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.send("button", 0)
        notes = [row["備考"] for row in self.rows("撮影スキップ")]
        self.assertEqual(notes, ["対象外"])
        self.assertEqual(self.ws.beeps.count("warning"), 1)
        self.assertEqual(self.ws.activated, [])

    def test_button_does_not_restore_minimized(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.minimized.add(TERM)
        self.send("button", TERM)
        self.assertEqual(self.ws.activated, [])
        self.assertEqual(self.rows("撮影スキップ")[0]["備考"], "最小化")


class ManualAnyWindowTest(WorkerTestCase):  # TC-028
    def test_hotkey_captures_window_without_rule(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", OTHER)
        self.assertEqual(len(self.images()), 1)
        row = self.rows("撮影")[0]
        self.assertEqual(
            (row["トリガー"], row["ルール名"], row["識別名"]), ("hotkey", "その他", "memo")
        )
        self.assertEqual(self.rows("撮影スキップ"), [])
        self.assertIn("その他", str(self.images()[0]))

    def test_button_captures_window_without_rule(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.foreground = OWN
        self.send("button", OTHER)
        self.assertEqual(self.ws.activated, [OTHER])
        self.assertEqual(self.rows("撮影")[0]["ルール名"], "その他")

    def test_fallback_uses_auto_method(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.foreground = OTHER
        self.ws.blank_printwindow.add(OTHER)
        self.send("hotkey", OTHER)
        self.assertEqual(self.ws.grabs, [("printwindow", OTHER), ("screen", OTHER)])
        self.assertEqual(self.rows("撮影")[0]["備考"], "screenで撮り直し")

    def test_empty_title_label_is_unknown(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.windows[OTHER] = WindowInfo(OTHER, 3, "notepad.exe", "N", "")
        self.send("hotkey", OTHER)
        self.assertEqual(self.rows("撮影")[0]["識別名"], "unknown")

    def test_auto_triggers_still_require_rule(self) -> None:
        self.set_mode(MODE_AUTO)
        for kind in ("focus", "enter", "click", "title_change", "save"):
            self.send(kind, OTHER)
            self.advance(5)
        self.assertEqual(self.images(), [])
        self.assertEqual(self.rows("撮影スキップ"), [])

    def test_matching_rule_is_still_used(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", TERM)
        row = self.rows("撮影")[0]
        self.assertEqual((row["ルール名"], row["識別名"]), ("Term", "host01"))

    def test_stop_and_own_window_are_not_captured(self) -> None:
        self.send("hotkey", OTHER)
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", OWN)
        self.assertEqual(self.images(), [])


class ModeTest(WorkerTestCase):
    def test_stop_captures_nothing(self) -> None:  # TC-007
        for kind in ("hotkey", "focus", "enter", "click", "title_change", "save"):
            self.send(kind, TERM)
            self.advance(5)
        self.assertEqual(self.images(), [])
        self.assertEqual(self.rows(), [])

    def test_manual_only_hotkey(self) -> None:  # TC-007
        self.set_mode(MODE_MANUAL)
        for kind in ("focus", "enter", "click", "title_change", "save"):
            self.send(kind, TERM)
            self.advance(5)
        self.assertEqual(self.images(), [])
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 1)
        capture = self.rows("撮影")[0]
        self.assertEqual(capture["トリガー"], "hotkey")
        self.assertEqual(capture["モード"], MODE_MANUAL)
        self.assertEqual(capture["識別名"], "host01")
        self.assertEqual(self.rows("モード変更")[0]["備考"], "停止→手動のみ")
        self.assertIn("ok", self.ws.beeps)

    def test_trigger_not_in_rule_is_ignored(self) -> None:
        self.set_mode(MODE_AUTO)
        self.send("save", TERM)
        self.send("title_change", BOOK)
        self.assertEqual(self.images(), [])

    def test_hotkey_without_foreground_window_is_logged(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", 0)
        self.send("focus", 0)
        self.send("hotkey", OWN)
        skips = self.rows("撮影スキップ")
        self.assertEqual([row["備考"] for row in skips], ["対象外"])
        self.assertEqual(self.ws.beeps.count("warning"), 1)


class DelayTest(WorkerTestCase):
    def test_delay_restarts(self) -> None:  # TC-008
        self.set_mode(MODE_AUTO)
        self.send("enter", TERM)
        self.advance(0.5)
        self.send("enter", TERM)
        self.advance(0.4)
        self.send("enter", TERM)
        self.advance(0.9)
        self.assertEqual(self.images(), [])
        self.advance(0.2)
        self.assertEqual(len(self.images()), 1)
        self.advance(5)
        self.assertEqual(len(self.images()), 1)

    def test_delay_cancelled_by_mode_change(self) -> None:  # TC-009
        self.set_mode(MODE_AUTO)
        self.send("enter", TERM)
        self.advance(0.5)
        self.set_mode(MODE_MANUAL)
        self.advance(2)
        self.assertEqual(self.images(), [])
        self.assertEqual(self.rows("撮影スキップ"), [])

    def test_timeout_follows_deadline(self) -> None:
        self.set_mode(MODE_AUTO)
        self.assertIsNone(self.worker._next_timeout())
        self.send("click", TERM)
        self.assertAlmostEqual(self.worker._next_timeout() or 0, 1.0)


class IntervalTest(WorkerTestCase):
    def test_min_interval(self) -> None:  # TC-010
        self.set_mode(MODE_AUTO)
        self.send("focus", BOOK)
        self.ws.content[BOOK] = 3
        self.advance(1)
        self.send("focus", BOOK)
        self.assertEqual(len(self.images()), 1)
        self.assertEqual(self.rows("撮影スキップ")[0]["備考"], "最短間隔")
        self.send("hotkey", BOOK)
        self.ws.content[BOOK] = 4
        self.send("hotkey", BOOK)
        self.assertEqual(len(self.images()), 3)
        self.advance(2.5)
        self.ws.content[BOOK] = 5
        self.send("focus", BOOK)
        self.assertEqual(len(self.images()), 4)


class DuplicateTest(WorkerTestCase):
    def test_duplicate_is_skipped(self) -> None:  # TC-011
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", TERM)
        self.advance(1)
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 1)
        self.assertEqual(self.rows("撮影スキップ")[0]["備考"], "重複")

    def test_saved_again_after_delete(self) -> None:  # TC-012、TC-019
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", TERM)
        first = self.images()[0]
        self.worker.handle(DeleteLastRequest())
        self.assertFalse(first.exists())
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 1)
        self.assertTrue(self.images()[0].name.startswith("0002_"))
        kinds = [row["種別"] for row in self.rows()]
        self.assertEqual(kinds, ["モード変更", "撮影", "削除", "撮影"])
        deleted = self.rows("削除")[0]
        self.assertEqual(deleted["ファイルパス"], self.rows("撮影")[0]["ファイルパス"])
        self.worker.handle(DeleteLastRequest())
        self.worker.handle(DeleteLastRequest())
        self.assertEqual(self.notices[-1].message, "削除できる画像がありません")


class CaptureMethodTest(WorkerTestCase):
    def test_auto_retakes_with_screen(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.foreground = BOOK
        self.ws.blank_printwindow.add(BOOK)
        self.send("hotkey", BOOK)
        self.assertEqual(self.ws.grabs, [("printwindow", BOOK), ("screen", BOOK)])
        self.assertEqual(self.rows("撮影")[0]["備考"], "screenで撮り直し")

    def test_blank_failure(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.foreground = TERM
        self.ws.blank_printwindow.add(BOOK)
        self.send("hotkey", BOOK)
        self.assertEqual(self.images(), [])
        self.assertEqual(self.rows("失敗")[0]["備考"], "黒画像")
        self.assertIn("warning", self.ws.beeps)

    def test_minimized(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.ws.minimized.add(TERM)
        self.send("hotkey", TERM)
        self.assertEqual(self.rows("撮影スキップ")[0]["備考"], "最小化")


class BurnInTest(WorkerTestCase):  # TC-027
    def _worker_with(self, config_text: str) -> CaptureWorker:
        return CaptureWorker(
            parse_config(config_text),
            self.storage,
            self.session,
            self.requests,
            self.notices.append,
            self.ws,
            clock=lambda: self.time,
            now=lambda: self.wall,
        )

    def test_off_by_default_does_not_burn(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 1)
        self.assertEqual(self.ws.burns, [])

    def test_on_burns_with_stamp(self) -> None:
        self.worker = self._worker_with(CONFIG.replace("[settings]", "[settings]\nburn_in = true"))
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 1)
        self.assertEqual(len(self.ws.burns), 1)
        self.assertIn("host01", self.ws.burns[0])


class OtherRequestTest(WorkerTestCase):
    def test_report_request(self) -> None:
        self.set_mode(MODE_MANUAL)
        self.send("hotkey", TERM)
        self.worker.handle(ReportRequest("CASE", self.wall.date()))
        self.assertEqual(self.notices[-1].kind, "report")
        self.assertTrue(self.storage.report_path("CASE", self.wall.date()).exists())

    def test_watcher_error(self) -> None:
        self.set_mode(MODE_AUTO)
        self.worker.handle(WatcherErrorRequest("ホットキー登録エラー"))
        self.assertEqual(self.rows("失敗")[0]["備考"], "ホットキー登録エラー")

    def test_mode_change_logged(self) -> None:
        self.set_mode(MODE_AUTO)
        self.set_mode(MODE_STOP)
        notes = [row["備考"] for row in self.rows("モード変更")]
        self.assertEqual(notes, ["停止→自動", "自動→停止"])

    def test_process_due_exception_does_not_stop_worker_run(self) -> None:
        self.set_mode(MODE_AUTO)
        self.send("enter", TERM)
        original = self.worker.process_due
        calls = 0

        def flaky() -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("boom")
            original()

        self.worker.process_due = flaky  # type: ignore[method-assign]
        self.requests = queue.Queue()
        self.worker.requests = self.requests
        self.requests.put(ModeChangedRequest(MODE_AUTO, MODE_AUTO))
        self.requests.put(StopRequest())
        self.worker.run()
        self.assertTrue(
            any(n.kind == "failed" and "RuntimeError" in n.message for n in self.notices)
        )

    def test_case_switch_does_not_skip_first_image_as_duplicate(self) -> None:
        self.set_mode(MODE_MANUAL, case_id="CASE1")
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 1)
        self.set_mode(MODE_MANUAL, case_id="CASE2")
        self.send("hotkey", TERM)
        self.assertEqual(len(self.images()), 2)
        self.assertEqual(self.rows("撮影スキップ"), [])


if __name__ == "__main__":
    unittest.main()
