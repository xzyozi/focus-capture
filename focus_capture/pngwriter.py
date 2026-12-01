"""PNG の生成（FC-DD-001 の F-013、FC-DS-001 の 2.2.6）。"""

from __future__ import annotations

import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
COMPRESSION_LEVEL = 6


def _chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def bgra_to_rgb(bgra: bytes) -> bytes:
    """BGRA の画素列からアルファを除き、RGB の順に並べ替える。"""
    if len(bgra) % 4 != 0:
        raise ValueError("BGRA の長さが 4 の倍数ではありません")
    count = len(bgra) // 4
    rgb = bytearray(count * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    return bytes(rgb)


def encode_png(width: int, height: int, bgra: bytes) -> bytes:
    """32bit BGRA・トップダウンの画素から PNG のバイト列を作る。"""
    if width < 1 or height < 1:
        raise ValueError("幅と高さは 1 以上にしてください")
    if len(bgra) != width * height * 4:
        raise ValueError("画素の長さが幅 × 高さ × 4 と一致しません")
    rgb = bgra_to_rgb(bgra)
    stride = width * 3
    raw = bytearray()
    for row in range(height):
        raw.append(0)  # フィルター種別 0（None）
        raw += rgb[row * stride : (row + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"".join(
        (
            PNG_SIGNATURE,
            _chunk(b"IHDR", ihdr),
            _chunk(b"IDAT", zlib.compress(bytes(raw), COMPRESSION_LEVEL)),
            _chunk(b"IEND", b""),
        )
    )


def read_png_size(header: bytes) -> tuple[int, int]:
    """PNG の先頭 24 バイトから幅と高さを読む。"""
    if len(header) < 24 or not header.startswith(PNG_SIGNATURE) or header[12:16] != b"IHDR":
        raise ValueError("PNG のヘッダーではありません")
    width, height = struct.unpack(">II", header[16:24])
    return int(width), int(height)
