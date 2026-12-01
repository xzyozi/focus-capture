"""pngwriter のテスト（FC-TEST-001 の TC-014）。"""

from __future__ import annotations

import struct
import unittest
import zlib

from focus_capture.pngwriter import PNG_SIGNATURE, encode_png, read_png_size


def decode_png(data: bytes) -> tuple[int, int, bytes, list[bytes]]:
    """テスト用の最小の復号。チャンクの CRC も検査する。"""
    assert data.startswith(PNG_SIGNATURE)
    offset = len(PNG_SIGNATURE)
    kinds: list[bytes] = []
    idat = b""
    width = height = 0
    while offset < len(data):
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        kind = data[offset + 4 : offset + 8]
        body = data[offset + 8 : offset + 8 + length]
        (crc,) = struct.unpack(">I", data[offset + 8 + length : offset + 12 + length])
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF
        kinds.append(kind)
        if kind == b"IHDR":
            width, height, depth, color, comp, filt, inter = struct.unpack(">IIBBBBB", body)
            assert (depth, color, comp, filt, inter) == (8, 2, 0, 0, 0)
        elif kind == b"IDAT":
            idat += body
        offset += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 3
    rows = []
    for row in range(height):
        start = row * (stride + 1)
        assert raw[start] == 0
        rows.append(raw[start + 1 : start + 1 + stride])
    return width, height, b"".join(rows), kinds


def bgra_image(width: int, height: int) -> tuple[bytes, bytes]:
    bgra = bytearray()
    rgb = bytearray()
    for i in range(width * height):
        r, g, b = (i * 7) % 256, (i * 13) % 256, (i * 29) % 256
        bgra += bytes((b, g, r, 255))
        rgb += bytes((r, g, b))
    return bytes(bgra), bytes(rgb)


class EncodePngTest(unittest.TestCase):
    def test_round_trip(self) -> None:  # TC-014
        for width, height in [(1, 1), (3, 2), (5, 3), (17, 9)]:
            with self.subTest(size=(width, height)):
                bgra, rgb = bgra_image(width, height)
                data = encode_png(width, height, bgra)
                decoded_w, decoded_h, pixels, kinds = decode_png(data)
                self.assertEqual((decoded_w, decoded_h), (width, height))
                self.assertEqual(pixels, rgb)
                self.assertEqual(kinds, [b"IHDR", b"IDAT", b"IEND"])
                self.assertEqual(read_png_size(data[:24]), (width, height))

    def test_deterministic(self) -> None:
        bgra, _ = bgra_image(4, 4)
        self.assertEqual(encode_png(4, 4, bgra), encode_png(4, 4, bgra))

    def test_invalid_input(self) -> None:
        with self.assertRaises(ValueError):
            encode_png(0, 1, b"")
        with self.assertRaises(ValueError):
            encode_png(2, 2, b"\x00" * 15)


if __name__ == "__main__":
    unittest.main()
