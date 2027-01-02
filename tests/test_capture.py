"""capture の画素処理のテスト（FC-TEST-001 の TC-013）。"""

from __future__ import annotations

import unittest

from focus_capture.capture import (
    CAPTURE_AUTO,
    CAPTURE_PRINTWINDOW,
    NOTE_RETAKEN,
    CaptureFailed,
    Image,
    WindowInfo,
    crop,
    is_blank,
    make_image,
    take_picture,
)

BLACK = b"\x00\x00\x00\xff"
WHITE = b"\xff\xff\xff\xff"


def image_with(width: int, height: int, marks: int) -> bytes:
    """先頭から `marks` 個の画素を白、残りを黒にした画素列。"""
    return WHITE * marks + BLACK * (width * height - marks)


class IsBlankTest(unittest.TestCase):
    def test_single_color(self) -> None:  # TC-013
        self.assertTrue(is_blank(make_image(64, 32, BLACK * 64 * 32)))
        self.assertTrue(is_blank(make_image(64, 32, WHITE * 64 * 32)))

    def test_threshold(self) -> None:  # TC-013
        # 128 × 128 はすべての画素を調べる。白 98 点は 99.40% が黒、白 81 点は 99.51% が黒。
        self.assertFalse(is_blank(make_image(128, 128, image_with(128, 128, 98))))
        self.assertTrue(is_blank(make_image(128, 128, image_with(128, 128, 81))))

    def test_alpha_is_ignored(self) -> None:
        pixels = (b"\x00\x00\x00\x00" + BLACK) * 50
        self.assertTrue(is_blank(make_image(10, 10, pixels)))

    def test_window_like_image(self) -> None:  # TC-013
        width, height = 400, 300
        rows = []
        for y in range(height):
            if y < 30:
                rows.append(WHITE * width)  # タイトルバー
            else:
                rows.append((BLACK * 7 + WHITE) * (width // 8))  # 文字
        self.assertFalse(is_blank(make_image(width, height, b"".join(rows))))

    def test_empty(self) -> None:  # TC-013
        empty = make_image(1, 1, BLACK)
        object.__setattr__(empty, "width", 0)
        self.assertTrue(is_blank(empty))


class CropTest(unittest.TestCase):
    def test_crop(self) -> None:
        pixels = b"".join(bytes((x, y, 0, 255)) for y in range(4) for x in range(5))
        image = make_image(5, 4, pixels)
        part = crop(image, 1, 2, 3, 2)
        self.assertEqual((part.width, part.height), (3, 2))
        self.assertEqual(part.pixels[:4], bytes((1, 2, 0, 255)))
        self.assertIs(crop(image, 0, 0, 5, 4), image)
        clipped = crop(image, -2, -2, 10, 10)
        self.assertEqual((clipped.width, clipped.height), (5, 4))

    def test_crop_negative_and_out_of_bounds(self) -> None:
        pixels = b"".join(bytes((x, y, 0, 255)) for y in range(4) for x in range(5))
        image = make_image(5, 4, pixels)
        partial = crop(image, -2, 0, 4, 4)
        self.assertEqual((partial.width, partial.height), (2, 4))
        self.assertEqual(partial.pixels[:4], bytes((0, 0, 0, 255)))
        partial_y = crop(image, 1, -1, 3, 3)
        self.assertEqual((partial_y.width, partial_y.height), (3, 2))
        self.assertEqual(partial_y.pixels[:4], bytes((1, 0, 0, 255)))
        for rect in ((-10, 0, 5, 4), (5, 0, 2, 2), (0, -5, 2, 2), (1, 1, 0, 2), (1, 1, -2, 2)):
            with self.subTest(rect=rect), self.assertRaises(ValueError):
                crop(image, *rect)


class _CropErrorWindowSystem:
    own_pid = 1

    def __init__(self, fallback: Image) -> None:
        self._fallback = fallback
        self.screen_calls = 0

    def get_window_info(self, hwnd: int) -> WindowInfo | None:
        return None

    def is_minimized(self, hwnd: int) -> bool:
        return False

    def is_foreground(self, hwnd: int) -> bool:
        return True

    def activate(self, hwnd: int) -> None:
        pass

    def grab_printwindow(self, hwnd: int) -> Image:
        raise ValueError("切り出す範囲が空です")

    def grab_screen(self, hwnd: int) -> Image:
        self.screen_calls += 1
        return self._fallback

    def burn_in(self, image: Image, text: str, hwnd: int) -> Image:
        return image

    def beep_warning(self) -> None:
        pass

    def beep_ok(self) -> None:
        pass


class TakePictureCropErrorTest(unittest.TestCase):
    def test_printwindow_value_error_becomes_capture_failed(self) -> None:
        ws = _CropErrorWindowSystem(make_image(2, 2, image_with(2, 2, 2)))
        with self.assertRaises(CaptureFailed):
            take_picture(ws, 1, CAPTURE_PRINTWINDOW)

    def test_auto_retries_screen_on_printwindow_value_error(self) -> None:
        fallback = make_image(2, 2, WHITE + BLACK + WHITE + BLACK)
        ws = _CropErrorWindowSystem(fallback)
        image, note = take_picture(ws, 1, CAPTURE_AUTO)
        self.assertIs(image, fallback)
        self.assertEqual(note, NOTE_RETAKEN)
        self.assertEqual(ws.screen_calls, 1)


if __name__ == "__main__":
    unittest.main()
