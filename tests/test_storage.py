"""storage のテスト（FC-TEST-001 の TC-015〜TC-020）。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from focus_capture.storage import (
    KIND_CAPTURE,
    KIND_DELETE,
    KIND_FAIL,
    KIND_MODE,
    KIND_SKIP,
    LOG_COLUMNS,
    MAX_LABEL,
    LogRecord,
    Storage,
    StorageError,
    append_log_file,
    image_file_name,
    read_log_file,
    sanitize,
    sanitize_label,
)

WHEN = datetime(2026, 12, 1, 9, 30, 15)


class SanitizeTest(unittest.TestCase):
    def test_rules(self) -> None:  # TC-015
        cases = [
            ('a\\b/c:d*e?f"g<h>i|j', 10, "a_b_c_d_e_"),
            ("tab\there\x01", 20, "tab_here_"),
            ("  name. . ", 20, "name"),
            ("CON", 20, "_CON"),
            ("con.txt", 20, "_con.txt"),
            ("COM10", 20, "COM10"),
            ("abcdef  ", 5, "abcde"),
            ("abc d", 4, "abc"),
            ("...", 10, ""),
        ]
        for value, length, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(sanitize(value, length), expected)

    def test_label_default(self) -> None:  # TC-015
        self.assertEqual(sanitize_label(" . "), "unknown")
        self.assertEqual(len(sanitize_label("x" * 100)), MAX_LABEL)

    def test_file_name(self) -> None:  # TC-015
        self.assertEqual(image_file_name(1, WHEN, ""), "0001_093015.png")
        self.assertEqual(
            image_file_name(12, WHEN, "ログイン/確認"), "0012_093015_ログイン_確認.png"
        )
        self.assertEqual(image_file_name(10000, WHEN, " "), "10000_093015.png")


class StorageTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "evidence"
        self.storage = Storage(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_image_path(self) -> None:  # TC-015
        path = self.storage.image_path("CASE:1", WHEN, "TeraTerm", "host01", "手順", 1)
        self.assertEqual(
            self.storage.relative(path), "CASE_1/20261201/TeraTerm/host01/0001_093015_手順.png"
        )

    def test_outside_paths_rejected(self) -> None:  # TC-016
        path = self.storage.image_path("case", WHEN, "rule", "..", "", 1)
        self.assertEqual(path.parent.name, "unknown")
        self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))
        with self.assertRaises(StorageError):
            self.storage.image_path("   ", WHEN, "rule", "label", "", 1)

    def _storage_with_label_space(self, length: int) -> Storage:
        # 一時フォルダの長さに依存せず、書き込みはせずにパスだけを検証する。
        root = Path(self.root.anchor)
        tmp = root / "d" / "CASE" / "20261201" / "CONx" / ("l" * length) / "0001_093015.png.tmp"
        return Storage(root / ("d" * (1 + 259 - len(str(tmp)))))

    def test_long_path_shortens_label(self) -> None:  # TC-015
        storage = self._storage_with_label_space(8)
        for label in ("abcdefgh", "abcdefghi", "abcdefgh" + "x" * 56):
            with self.subTest(label=label):
                path = storage.image_path("CASE", WHEN, "CONx", label, "", 1)
                self.assertEqual(len(str(path.absolute()) + ".tmp"), 259)
                self.assertEqual(
                    storage.relative(path), "CASE/20261201/CONx/abcdefgh/0001_093015.png"
                )

    def test_long_path_trims_trailing_dots_and_spaces(self) -> None:
        storage = self._storage_with_label_space(10)
        path = storage.image_path("CASE", WHEN, "CONx", "abcdefgh. xyz", "", 1)
        self.assertEqual(path.parent.name, "abcdefgh")

    def test_long_path_rejects_an_invalid_or_too_short_label(self) -> None:
        storage = self._storage_with_label_space(8)
        for label in ("........b", "............b", "abcdefg. x", "CON     x"):
            with self.subTest(label=label), self.assertRaises(StorageError):
                storage.image_path("CASE", WHEN, "CONx", label, "", 1)

    def test_long_path_never_shortens_the_rule_or_case(self) -> None:
        for length in (7, 3):
            with self.subTest(length=length), self.assertRaises(StorageError):
                self._storage_with_label_space(length).image_path(
                    "CASE", WHEN, "CONx", "abcdefgh", "", 1
                )

    def test_seq(self) -> None:  # TC-017
        first = self.storage.save_image("case", WHEN, "rule", "label", "", b"png1")
        second = self.storage.save_image("case", WHEN, "rule", "other", "", b"png2")
        self.assertEqual((first.seq, second.seq), (1, 2))
        next_day = WHEN.replace(day=2)
        self.assertEqual(self.storage.save_image("case", next_day, "rule", "l", "", b"x").seq, 1)
        self.assertEqual(self.storage.save_image("other", WHEN, "rule", "l", "", b"x").seq, 1)

    def test_seq_continues_from_existing_files(self) -> None:  # TC-017
        day = self.storage.day_dir("case", WHEN.date())
        (day / "rule" / "label").mkdir(parents=True)
        (day / "rule" / "label" / "0007_000000.png").write_bytes(b"x")
        record = LogRecord(WHEN, KIND_DELETE, "自動", file_path="case/20261201/r/l/0009_1.png")
        self.storage.append_log("case", record)
        fresh = Storage(self.root)
        self.assertEqual(fresh.save_image("case", WHEN, "rule", "l", "", b"x").seq, 10)

    def test_seq_skips_existing_name(self) -> None:  # TC-017
        storage = Storage(self.root)
        storage._next_seq[("case", WHEN.date())] = 1
        target = storage.image_path("case", WHEN, "rule", "label", "", 1)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"other")
        saved = storage.save_image("case", WHEN, "rule", "label", "", b"png")
        self.assertEqual(saved.seq, 2)
        self.assertEqual(target.read_bytes(), b"other")

    def test_saved_image(self) -> None:
        saved = self.storage.save_image("case", WHEN, "rule", "label", "step", b"data")
        self.assertEqual(saved.path.read_bytes(), b"data")
        self.assertEqual(saved.rel_path, "case/20261201/rule/label/0001_093015_step.png")
        self.assertEqual(len(saved.sha256), 64)
        self.assertEqual(list(saved.path.parent.glob("*.tmp")), [])


class LogTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "log.csv"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_columns_and_encoding(self) -> None:  # TC-018
        records = [
            LogRecord(
                WHEN, KIND_CAPTURE, "手動のみ", "hotkey", "R", "L", "手順,1", "a/b.png", "f" * 64
            ),
            LogRecord(WHEN, KIND_SKIP, "自動", "focus", "R", "L", note="最短間隔"),
            LogRecord(WHEN, KIND_FAIL, "自動", "enter", "R", "L", note="黒画像"),
            LogRecord(
                WHEN, KIND_DELETE, "自動", "", "R", "L", file_path="a/b.png", sha256="f" * 64
            ),
            LogRecord(WHEN, KIND_MODE, "停止", note="自動→停止"),
        ]
        for record in records:
            append_log_file(self.path, record)
        data = self.path.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", data)
        text = data.decode("utf-8")
        self.assertTrue(text.startswith(",".join(LOG_COLUMNS) + "\n"))
        rows = read_log_file(self.path)
        self.assertEqual([row["種別"] for row in rows], [r.kind for r in records])
        self.assertEqual(rows[0]["日時"], "2026-12-01 09:30:15")
        self.assertEqual(rows[0]["手順名"], "手順,1")
        self.assertEqual(rows[4]["備考"], "自動→停止")
        self.assertEqual(rows[4]["トリガー"], "")

    def test_broken_tail_and_bad_rows(self) -> None:  # TC-020
        append_log_file(self.path, LogRecord(WHEN, KIND_MODE, "自動", note="a"))
        with open(self.path, "ab") as stream:
            stream.write("2026-12-01 09:30:16,撮影,自動".encode())
        append_log_file(self.path, LogRecord(WHEN, KIND_MODE, "停止", note="b"))
        rows = read_log_file(self.path)
        self.assertEqual([row["備考"] for row in rows], ["a", "b"])

    def test_bom_csv_rejected_with_clear_message(self) -> None:
        header = ",".join(LOG_COLUMNS) + "\n"
        self.path.write_bytes(b"\xef\xbb\xbf" + header.encode("utf-8"))
        with self.assertRaises(StorageError) as context:
            read_log_file(self.path)
        self.assertIn("BOM", str(context.exception))


if __name__ == "__main__":
    unittest.main()
