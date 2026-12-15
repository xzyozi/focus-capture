"""GUI 版の名前付きミューテックスのテスト（Issue #37）。Windows 専用。

バーの起動中はミューテックスを保持する。保持しないと、多重起動を防げず、
CLI の `capture` も GUI 版の起動中を検出できない。
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START_TIMEOUT = 20.0
HOLD_SECONDS = 3.0


def _mutex_exists(name: str) -> bool:
    from focus_capture import winapi as w

    handle = w.CreateMutexW(None, False, name)
    exists = ctypes.get_last_error() == w.ERROR_ALREADY_EXISTS
    if handle:
        w.CloseHandle(handle)
    return exists


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False
    )
    process.wait(timeout=10)


@unittest.skipUnless(sys.platform == "win32", "Windows 専用")
class GuiMutexTest(unittest.TestCase):
    def setUp(self) -> None:
        from focus_capture.app import MUTEX_NAME

        self.name = MUTEX_NAME
        if _mutex_exists(self.name):
            self.skipTest("既にバーが起動しているため試せません")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _start(self, config_text: str) -> subprocess.Popen[bytes]:
        config = self.root / "config.toml"
        config.write_text(config_text, encoding="utf-8", newline="\n")
        process = subprocess.Popen(
            [sys.executable, "-m", "focus_capture.app", "--config", str(config)],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(_kill_tree, process)
        return process

    def test_mutex_is_held_while_bar_is_running(self) -> None:
        process = self._start(f'[settings]\nsave_root = "{(self.root / "out").as_posix()}"\n')
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and not _mutex_exists(self.name):
            self.assertIsNone(process.poll(), "バーが起動中に終了した")
            time.sleep(0.05)
        self.assertTrue(_mutex_exists(self.name), "ミューテックスが作られなかった")
        time.sleep(HOLD_SECONDS)  # 設定の読み込みと、バーの表示が終わるまで待つ
        self.assertIsNone(process.poll(), "バーが終了した")
        self.assertTrue(_mutex_exists(self.name), "起動後にミューテックスが解放された")


if __name__ == "__main__":
    unittest.main()
