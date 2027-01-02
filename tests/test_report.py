"""report のテスト（FC-TEST-001 の TC-021、TC-022）。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from focus_capture.pngwriter import encode_png
from focus_capture.report import ReportError, export_report, generate_report
from focus_capture.storage import KIND_CAPTURE, KIND_DELETE, LogRecord, Storage

WHEN = datetime(2026, 12, 1, 10, 0, 0)


class ReportTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def capture(self, label: str, step: str, width: int = 2) -> str:
        png = encode_png(width, 1, b"\x10\x20\x30\xff" * width)
        saved = self.storage.save_image("CASE", WHEN, "Rule", label, step, png)
        self.storage.append_log(
            "CASE",
            LogRecord(
                WHEN,
                KIND_CAPTURE,
                "自動",
                "hotkey",
                "Rule",
                label,
                step,
                saved.rel_path,
                saved.sha256,
            ),
        )
        return saved.rel_path

    def test_deleted_images_are_excluded(self) -> None:  # TC-021
        first = self.capture("host 01", "ログイン")
        second = self.capture("host01", "確認")
        third = self.capture("host01", "")
        self.storage.append_log(
            "CASE", LogRecord(WHEN, KIND_DELETE, "自動", file_path=second, sha256="x")
        )
        path = generate_report(self.storage, "CASE", WHEN.date(), WHEN)
        self.assertEqual(path.name, "CASE_20261201_report.html")
        data = path.read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        text = data.decode("utf-8")
        self.assertIn("<tr><th>枚数</th><td>2</td></tr>", text)
        self.assertIn(
            'src="Rule/host%2001/0001_100000_%E3%83%AD%E3%82%B0%E3%82%A4%E3%83%B3.png"', text
        )
        self.assertNotIn(second.rsplit("/", 1)[-1], text)
        self.assertLess(text.index("0001"), text.index(third.rsplit("/", 1)[-1]))
        self.assertIn('width="2"', text)
        self.assertTrue((path.parent / first.split("/", 2)[2]).exists())

    def test_width_is_limited(self) -> None:
        self.capture("host01", "", width=2000)
        text = generate_report(self.storage, "CASE", WHEN.date(), WHEN).read_text(encoding="utf-8")
        self.assertIn('width="960"', text)

    def test_missing_file_and_escape(self) -> None:  # TC-022
        rel = self.capture("<script>", 'a&b"c')
        (self.storage.save_root / rel).unlink()
        text = generate_report(self.storage, "CASE", WHEN.date(), WHEN).read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("a&amp;b&quot;c", text)
        self.assertNotIn("<script>", text)
        self.assertIn("ファイルが見つかりません", text)

    def test_missing_log(self) -> None:
        with self.assertRaises(ReportError):
            generate_report(self.storage, "CASE", WHEN.date(), WHEN)

    def test_export_report_returns_path_and_count(self) -> None:
        self.capture("host01", "手順1")
        self.capture("host01", "手順2")
        path, count = export_report(self.storage, "CASE", WHEN.date(), WHEN)
        self.assertTrue(path.exists())
        self.assertEqual(count, 2)


if __name__ == "__main__":
    unittest.main()
