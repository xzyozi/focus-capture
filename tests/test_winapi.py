"""Windows 専用のテスト（FC-BD-001 の NFR-008、撮影の動作確認）。"""

from __future__ import annotations

import sys
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows 専用")
class WinApiTest(unittest.TestCase):
    def test_all_functions_have_signatures(self) -> None:  # NFR-008
        from focus_capture import winapi

        self.assertGreater(len(winapi.FUNCTIONS), 40)
        for function in winapi.FUNCTIONS:
            with self.subTest(function=function.__name__):
                self.assertIsNotNone(function.argtypes)
                self.assertIsNotNone(function.restype)

    def test_grab_desktop_window(self) -> None:
        """前面のウィンドウを撮り、焼き込みと PNG の生成まで通す。"""
        from focus_capture import winapi
        from focus_capture.capture import Win32WindowSystem
        from focus_capture.pngwriter import encode_png

        ws = Win32WindowSystem()
        hwnd = winapi.GetForegroundWindow()
        if not hwnd or winapi.IsIconic(hwnd):
            self.skipTest("撮影できる前面のウィンドウがありません")
        info = ws.get_window_info(int(hwnd))
        self.assertIsNotNone(info)
        image = ws.grab_printwindow(int(hwnd))
        self.assertEqual(len(image.pixels), image.width * image.height * 4)
        burned = ws.burn_in(image, "2026-12-01 10:00:00 Test label", int(hwnd))
        self.assertEqual(burned.pixel_hash, image.pixel_hash)
        self.assertNotEqual(burned.pixels, image.pixels)
        self.assertTrue(
            encode_png(burned.width, burned.height, burned.pixels).startswith(b"\x89PNG")
        )


if __name__ == "__main__":
    unittest.main()
