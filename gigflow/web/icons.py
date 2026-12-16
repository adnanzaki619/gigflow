"""The app icon (a white check mark on a blue square), drawn as a PNG without any image library."""

from __future__ import annotations

import struct
import zlib
from functools import lru_cache

BACKGROUND = (29, 78, 216)
SIZES = (180, 192, 512)

# the check mark, as fractions of the icon size
_POINTS = ((0.27, 0.53), (0.43, 0.69), (0.74, 0.33))
_WIDTH = 0.095


def _distance(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return ((px - (ax + t * dx)) ** 2 + (py - (ay + t * dy)) ** 2) ** 0.5


def _chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


@lru_cache(maxsize=None)
def render(size: int) -> bytes:
    if size not in SIZES:
        raise ValueError(f"No icon of size {size}")
    pts = [(x * size, y * size) for x, y in _POINTS]
    half = _WIDTH * size / 2
    lo = int(min(p[0] for p in pts) - half - 2)
    hi = int(max(p[0] for p in pts) + half + 2)
    top = int(min(p[1] for p in pts) - half - 2)
    bottom = int(max(p[1] for p in pts) + half + 2)
    rows = []
    for y in range(size):
        row = bytearray([0])  # filter type 0
        for x in range(size):
            alpha = 0.0
            if lo <= x <= hi and top <= y <= bottom:
                d = min(_distance(x + 0.5, y + 0.5, pts[0], pts[1]), _distance(x + 0.5, y + 0.5, pts[1], pts[2]))
                alpha = max(0.0, min(1.0, half - d + 0.5))
            row += bytes(round(c + (255 - c) * alpha) for c in BACKGROUND)
        rows.append(bytes(row))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) \
        + _chunk(b"IEND", b"")
