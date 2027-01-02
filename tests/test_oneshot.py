"""AI エージェント向け CLI の処理本体と CLI のテスト（FC-TEST-001 の TC-029〜TC-032）。

撮影は偽物の WindowSystem に置き換える。ロックと実機の一覧は Windows でだけ試す。
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest import mock

from focus_capture import cli
from focus_capture.oneshot import (
    Result,
    exit_code,
    find_windows,
    run_capture,
    run_report,
    run_windows,
)
from focus_capture.rules import WindowInfo, parse_config
from focus_capture.storage import KIND_SKIP, Storage
from tests.test_worker import BOOK, CONFIG, OTHER, OWN, TERM, FakeWindows

WALL = datetime(2026, 12, 1, 9, 0, 0)
TERM2 = 150
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CAPTURE_KEYS = {"status", "reason", "message", "path", "rule", "label", "note", "candidates"}


class FakeLister(FakeWindows):
    def __init__(self) -> None:
        super().__init__()
        self.listed = [TERM, BOOK, OTHER]

    def list_windows(self) -> list[WindowInfo]:
        return [self.windows[hwnd] for hwnd in self.listed if hwnd in self.windows]


class OneshotTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = parse_config(CONFIG.replace('"/evidence"', f'"{self.root.as_posix()}"'))
        self.ws = FakeLister()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def capture(self, **target: Any) -> Result:
        return run_capture(
            self.ws,
            self.config,
            "CASE",
            "手順1",
            now=lambda: WALL,
            **target,
        )

    def images(self) -> list[Path]:
        return sorted(self.root.rglob("*.png"))

    def rows(self) -> list[dict[str, str]]:
        return Storage(self.root).read_log("CASE", WALL.date())


class WindowsTest(OneshotTestCase):  # TC-029
    def test_list_has_all_fields(self) -> None:
        self.ws.minimized.add(BOOK)
        result = run_windows(self.ws)
        self.assertEqual((result["status"], exit_code(result)), ("ok", 0))
        entries = {entry["hwnd"]: entry for entry in result["windows"]}
        self.assertEqual(set(entries), {TERM, BOOK, OTHER})
        self.assertEqual(
            entries[TERM],
            {
                "hwnd": TERM,
                "pid": 1,
                "process": "term.exe",
                "class": "T",
                "title": "host01 - Term",
                "minimized": False,
            },
        )
        self.assertTrue(entries[BOOK]["minimized"])

    def test_filter_by_process_and_title(self) -> None:
        self.assertEqual([i.hwnd for i in find_windows(self.ws, process="TERM.EXE")], [TERM])
        self.assertEqual([i.hwnd for i in find_windows(self.ws, title_regex="^memo$")], [OTHER])
        self.assertEqual(find_windows(self.ws, process="term.exe", title_regex="Book"), [])

    def test_invalid_regex_is_error(self) -> None:
        result = run_windows(self.ws, title_regex="(")
        self.assertEqual((result["status"], result["reason"]), ("error", "invalid_argument"))
        self.assertEqual(exit_code(result), 3)
        self.assertEqual(result["windows"], [])


class CaptureTest(OneshotTestCase):  # TC-030
    def test_saved_with_rule_and_cli_trigger(self) -> None:
        self.ws.foreground = OWN
        result = self.capture(hwnd=TERM)
        self.assertEqual((result["status"], exit_code(result)), ("saved", 0))
        self.assertEqual((result["rule"], result["label"]), ("Term", "host01"))
        path = Path(str(result["path"]))
        self.assertTrue(path.is_absolute())
        self.assertEqual(path.read_bytes()[:8], PNG_SIGNATURE)
        self.assertEqual(self.ws.activated, [TERM])
        rows = self.rows()
        self.assertEqual(
            (rows[0]["種別"], rows[0]["トリガー"], rows[0]["モード"]), ("撮影", "cli", "手動のみ")
        )
        self.assertEqual(rows[0]["手順名"], "手順1")

    def test_unlisted_window_uses_fallback_rule(self) -> None:
        result = self.capture(hwnd=OTHER)
        self.assertEqual(
            (result["status"], result["rule"], result["label"]), ("saved", "その他", "memo")
        )

    def test_find_by_process_and_title(self) -> None:
        self.assertEqual(self.capture(process="book.exe")["status"], "saved")
        self.assertEqual(self.capture(title_regex="^memo$")["rule"], "その他")

    def test_sequence_continues_between_calls(self) -> None:
        self.capture(hwnd=TERM)
        self.ws.content[TERM] = 9
        self.capture(hwnd=TERM)
        self.assertEqual([p.name[:4] for p in self.images()], ["0001", "0002"])

    def test_minimized_is_skipped_without_image(self) -> None:
        self.ws.minimized.add(TERM)
        result = self.capture(hwnd=TERM)
        self.assertEqual((result["status"], result["reason"]), ("skipped", "minimized"))
        self.assertEqual(exit_code(result), 1)
        self.assertEqual((self.images(), self.ws.activated), ([], []))
        self.assertEqual(self.rows()[0]["種別"], KIND_SKIP)

    def test_blank_image_fails(self) -> None:
        self.ws.blank_printwindow.add(TERM)
        result = self.capture(hwnd=TERM)
        self.assertEqual((result["status"], result["reason"]), ("failed", "blank"))
        self.assertEqual(exit_code(result), 2)
        self.assertEqual(self.rows()[0]["種別"], "失敗")

    def test_not_found(self) -> None:
        for target in ({"hwnd": 999}, {"process": "none.exe"}, {"title_regex": "zzz"}):
            with self.subTest(target=target):
                result = self.capture(**target)
                self.assertEqual((result["status"], result["reason"]), ("skipped", "not_found"))
                self.assertEqual(exit_code(result), 1)
        self.assertEqual(self.images(), [])

    def test_own_window_is_not_captured(self) -> None:
        result = self.capture(hwnd=OWN)
        self.assertEqual((result["status"], result["reason"]), ("skipped", "not_target"))
        self.assertEqual(self.images(), [])

    def test_ambiguous_returns_candidates(self) -> None:
        self.ws.windows[TERM2] = WindowInfo(TERM2, 5, "term.exe", "T", "host02 - Term")
        original = self.ws.list_windows
        self.ws.list_windows = lambda: [*original(), self.ws.windows[TERM2]]  # type: ignore[method-assign]
        result = self.capture(process="term.exe")
        self.assertEqual((result["status"], result["reason"]), ("error", "ambiguous"))
        self.assertEqual(exit_code(result), 3)
        self.assertEqual([c["hwnd"] for c in result["candidates"]], [TERM, TERM2])
        self.assertEqual(
            [c["title"] for c in result["candidates"]], ["host01 - Term", "host02 - Term"]
        )
        self.assertEqual(self.images(), [])

    def test_invalid_arguments(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "no target": {},
            "hwnd and process": {"hwnd": TERM, "process": "term.exe"},
            "bad regex": {"title_regex": "("},
        }
        for name, target in cases.items():
            with self.subTest(name):
                result = self.capture(**target)
                self.assertEqual(
                    (result["status"], result["reason"]), ("error", "invalid_argument")
                )
                self.assertEqual(exit_code(result), 3)
        empty = run_capture(self.ws, self.config, " ", hwnd=TERM)
        self.assertEqual((empty["status"], empty["reason"]), ("error", "invalid_argument"))
        self.assertEqual(self.images(), [])

    def test_same_keys_for_every_status(self) -> None:  # MCP のツールにしても形が変わらない
        self.ws.minimized.add(BOOK)
        self.ws.blank_printwindow.add(TERM)
        results = [
            self.capture(hwnd=OTHER),
            self.capture(hwnd=BOOK),
            self.capture(hwnd=TERM),
            self.capture(hwnd=999),
            self.capture(),
        ]
        self.assertEqual(
            [r["status"] for r in results], ["saved", "skipped", "failed", "skipped", "error"]
        )
        for result in results:
            self.assertEqual(set(result), CAPTURE_KEYS | {"warnings"})
            json.dumps(result)


EDGE = 500
EDGE_RULE = """
[[target]]
name = "Edge"
process = "edge.exe"
label_regex = '^(?P<label>.+?) - Edge'
capture = "screen"
"""


class OptionsTestCase(OneshotTestCase):
    """`screen` 方式のルール（Edge）を足した設定で、オプションを試す。"""

    def setUp(self) -> None:
        super().setUp()
        text = CONFIG.replace('"/evidence"', f'"{self.root.as_posix()}"') + EDGE_RULE
        self.config = parse_config(text)
        self.ws.windows[EDGE] = WindowInfo(EDGE, 6, "edge.exe", "E", "Intranet - Edge")
        self.ws.content[EDGE] = 3
        self.ws.listed.append(EDGE)


class NoActivateTest(OptionsTestCase):  # TC-034
    def test_default_activates_screen_target(self) -> None:
        self.ws.foreground = TERM
        result = self.capture(hwnd=EDGE)
        self.assertEqual(result["status"], "saved")
        self.assertEqual(self.ws.activated, [EDGE])

    def test_no_activate_skips_screen_target_that_is_not_foreground(self) -> None:
        self.ws.foreground = TERM
        result = self.capture(hwnd=EDGE, activate=False)
        self.assertEqual((result["status"], result["reason"]), ("skipped", "not_foreground"))
        self.assertEqual(exit_code(result), 1)
        self.assertEqual((self.images(), self.ws.activated), ([], []))
        self.assertEqual(self.rows()[0]["種別"], KIND_SKIP)

    def test_no_activate_captures_screen_target_that_is_foreground(self) -> None:
        self.ws.foreground = EDGE
        result = self.capture(hwnd=EDGE, activate=False)
        self.assertEqual(result["status"], "saved")
        self.assertEqual(self.ws.activated, [])

    def test_no_activate_captures_printwindow_target_without_taking_foreground(self) -> None:
        self.ws.foreground = OWN
        result = self.capture(hwnd=TERM, activate=False)
        self.assertEqual(result["status"], "saved")
        self.assertEqual(self.ws.activated, [])

    def test_no_activate_still_skips_minimized(self) -> None:
        self.ws.minimized.add(EDGE)
        result = self.capture(hwnd=EDGE, activate=False)
        self.assertEqual((result["status"], result["reason"]), ("skipped", "minimized"))


class RedactTitleTest(OptionsTestCase):  # TC-035
    def test_windows_titles_become_labels(self) -> None:
        result = run_windows(self.ws, redact_rules=self.config.rules)
        titles = {entry["hwnd"]: entry["title"] for entry in result["windows"]}
        self.assertEqual(
            titles, {TERM: "host01", BOOK: "unknown", OTHER: "unknown", EDGE: "Intranet"}
        )
        self.assertNotIn("host01 - Term", json.dumps(result, ensure_ascii=False))

    def test_not_redacted_by_default(self) -> None:
        result = run_windows(self.ws)
        self.assertIn("host01 - Term", [entry["title"] for entry in result["windows"]])

    def test_filter_uses_real_title(self) -> None:
        result = run_windows(self.ws, title_regex="^host01 - Term$", redact_rules=self.config.rules)
        self.assertEqual([(e["hwnd"], e["title"]) for e in result["windows"]], [(TERM, "host01")])

    def test_ambiguous_candidates_are_redacted(self) -> None:
        self.ws.windows[TERM2] = WindowInfo(TERM2, 5, "term.exe", "T", "host02 - Term")
        self.ws.listed.append(TERM2)
        result = self.capture(process="term.exe", redact_title=True)
        self.assertEqual((result["status"], result["reason"]), ("error", "ambiguous"))
        self.assertEqual([c["title"] for c in result["candidates"]], ["host01", "host02"])
        plain = self.capture(process="term.exe")
        self.assertEqual(
            [c["title"] for c in plain["candidates"]], ["host01 - Term", "host02 - Term"]
        )


class ReportTest(OneshotTestCase):  # TC-031
    def test_report_after_capture(self) -> None:
        self.capture(hwnd=TERM)
        result = run_report(self.config, "CASE", "20261201")
        self.assertEqual((result["status"], result["items"], exit_code(result)), ("saved", 1, 0))
        path = Path(str(result["path"]))
        self.assertTrue(path.is_file())
        self.assertEqual(path.name, "CASE_20261201_report.html")

    def test_default_date_is_today(self) -> None:
        self.capture(hwnd=TERM)
        result = run_report(self.config, "CASE", now=lambda: WALL)
        self.assertEqual(result["status"], "saved")

    def test_no_log_fails(self) -> None:
        result = run_report(self.config, "CASE", "20261201")
        self.assertEqual((result["status"], result["reason"]), ("failed", "report_failed"))
        self.assertEqual((exit_code(result), result["path"], result["items"]), (2, None, 0))

    def test_invalid_date_and_case_id(self) -> None:
        for case_id, date_text in (("CASE", "2026-12-01"), ("CASE", "20261301"), (" ", None)):
            with self.subTest(case_id=case_id, date=date_text):
                result = run_report(self.config, case_id, date_text)
                self.assertEqual(
                    (result["status"], result["reason"]), ("error", "invalid_argument")
                )


class CliParseTest(unittest.TestCase):  # TC-032
    def run_main(self, argv: list[str]) -> tuple[int, dict[str, object]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(argv)
        return code, json.loads(out.getvalue())

    def test_argument_errors_are_json_with_exit_code_3(self) -> None:
        for argv in (
            [],
            ["bogus"],
            ["capture"],
            ["capture", "--case-id", "C", "--hwnd", "abc"],
            ["capture", "--case-id", "C", "--hwnd", "0"],
            ["report"],
        ):
            with self.subTest(argv=argv):
                code, result = self.run_main(argv)
                self.assertEqual(code, 3)
                self.assertEqual(
                    (result["status"], result["reason"]), ("error", "invalid_argument")
                )

    def test_hwnd_accepts_hex(self) -> None:
        args = cli.build_parser().parse_args(["capture", "--case-id", "C", "--hwnd", "0x1A2B"])
        self.assertEqual(args.hwnd, 0x1A2B)

    def test_activate_and_redact_options(self) -> None:  # TC-034、TC-035
        parser = cli.build_parser()
        base = ["capture", "--case-id", "C", "--hwnd", "1"]
        default = parser.parse_args(base)
        self.assertEqual((default.activate, default.redact_title), (True, False))
        options = parser.parse_args([*base, "--no-activate", "--redact-title"])
        self.assertEqual((options.activate, options.redact_title), (False, True))
        windows = parser.parse_args(["windows", "--redact-title", "--config", "c.toml"])
        self.assertEqual((windows.redact_title, str(windows.config)), (True, "c.toml"))
        self.assertFalse(parser.parse_args(["windows"]).redact_title)

    def test_no_gui_modules_are_loaded(self) -> None:
        code = (
            "import sys, focus_capture.cli, focus_capture.oneshot; print('tkinter' in sys.modules)"
        )
        output = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        self.assertEqual(output.stdout.strip(), "False")


@unittest.skipUnless(sys.platform == "win32", "Windows 専用")
class WindowsOnlyTest(unittest.TestCase):  # TC-032
    def test_real_windows_redacted_by_config_without_rules(self) -> None:  # TC-035
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.toml"
            config.write_text(
                f'[settings]\nsave_root = "{Path(tmp).as_posix()}"\n', encoding="utf-8"
            )
            output = subprocess.run(
                [sys.executable, "-m", "focus_capture.cli", "windows", "--redact-title"]
                + ["--config", str(config)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertEqual(output.returncode, 0, output.stderr)
        result = json.loads(output.stdout)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["windows"])
        self.assertEqual({entry["title"] for entry in result["windows"]}, {"unknown"})

    def test_real_window_list(self) -> None:
        ws = cli.QuietWindowSystem()
        windows = ws.list_windows()
        self.assertTrue(all(info.title and info.pid != ws.own_pid for info in windows))

    def test_windows_command_does_not_load_tkinter(self) -> None:
        code = (
            "import sys, json, focus_capture.cli as c;"
            "code = c.main(['windows']);"
            "sys.stderr.write(str('tkinter' in sys.modules)); sys.exit(code)"
        )
        output = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8"
        )
        self.assertEqual(output.returncode, 0)
        self.assertEqual(json.loads(output.stdout)["status"], "ok")
        self.assertEqual(output.stderr.strip(), "False")

    def test_lock_rejects_when_gui_is_running(self) -> None:
        from focus_capture import winapi as w

        names = {"cli": "Local\\focus-capture-test-cli-a", "gui": "Local\\focus-capture-test-gui-a"}
        gui = w.CreateMutexW(None, False, names["gui"])
        self.addCleanup(w.CloseHandle, gui)
        with (
            mock.patch.object(cli, "CLI_MUTEX_NAME", names["cli"]),
            mock.patch("focus_capture.app.MUTEX_NAME", names["gui"]),
            self.assertRaises(cli._LockError) as caught,
            cli.capture_lock(),
        ):
            self.fail("GUI 版が起動中なのにロックを取れた")
        self.assertEqual(caught.exception.reason, "gui_running")

    def test_lock_waits_for_other_cli_then_times_out(self) -> None:
        from focus_capture import winapi as w

        names = {"cli": "Local\\focus-capture-test-cli-b", "gui": "Local\\focus-capture-test-gui-b"}
        holding = threading.Event()
        release = threading.Event()

        def hold() -> None:
            handle = w.CreateMutexW(None, False, names["cli"])
            w.WaitForSingleObject(handle, 1000)
            holding.set()
            release.wait(5)
            w.ReleaseMutex(handle)
            w.CloseHandle(handle)

        thread = threading.Thread(target=hold)
        thread.start()
        self.assertTrue(holding.wait(5))
        try:
            with (
                mock.patch.object(cli, "CLI_MUTEX_NAME", names["cli"]),
                mock.patch("focus_capture.app.MUTEX_NAME", names["gui"]),
                self.assertRaises(cli._LockError) as caught,
                cli.capture_lock(timeout_ms=100),
            ):
                self.fail("ほかの CLI が撮影中なのにロックを取れた")
            self.assertEqual(caught.exception.reason, "busy")
        finally:
            release.set()
            thread.join()
        with (
            mock.patch.object(cli, "CLI_MUTEX_NAME", names["cli"]),
            mock.patch("focus_capture.app.MUTEX_NAME", names["gui"]),
            cli.capture_lock(timeout_ms=1000),
        ):
            pass


class ErrorHandlingRegressionTest(unittest.TestCase):
    def test_run_capture_handles_list_windows_os_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = parse_config(
                f'[settings]\nsave_root = "{Path(tmp).as_posix()}"\n'
                '[[target]]\nname = "Term"\nprocess = "ttermpro.exe"\n'
            )

            class FailingWS(FakeLister):
                def list_windows(self) -> list[WindowInfo]:
                    raise OSError("EnumWindows failed")

            result = run_capture(FailingWS(), config, "CASE", process="ttermpro.exe")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["reason"], "unexpected")

    def test_run_report_handles_corrupted_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = parse_config(
                f'[settings]\nsave_root = "{root.as_posix()}"\n'
                '[[target]]\nname = "Term"\nprocess = "ttermpro.exe"\n'
            )
            log_path = root / "CASE" / "20261201" / "CASE_20261201_log.csv"
            log_path.parent.mkdir(parents=True)
            log_path.write_text("bad,header\n1,2\n", encoding="utf-8")
            result = run_report(config, "CASE", "20261201")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["reason"], "report_failed")

            log_path.write_bytes(b"\xff\xfe\x00invalid")
            result = run_report(config, "CASE", "20261201")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["reason"], "report_failed")


if __name__ == "__main__":
    unittest.main()
