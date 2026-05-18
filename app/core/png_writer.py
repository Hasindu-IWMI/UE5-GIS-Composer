"""
Pure-Python 16-bit grayscale PNG writer.
Avoids Pillow 16-bit quirks for UE5-compatible heightmaps.
"""

import os
import struct
import zlib

import numpy as np


def write_png_16bit(filepath: str, data: np.ndarray) -> dict:
    """
    Write a 16-bit grayscale PNG from a 2D uint16 numpy array.

    Returns:
        dict with file path, dimensions, and size in bytes.
    """
    h, w = data.shape
    data = np.clip(data, 0, 65535).astype(np.uint16)

    def make_chunk(chunk_type: bytes, chunk_data: bytes) -> bytes:
        c = chunk_type + chunk_data
        crc = struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
        return struct.pack(">I", len(chunk_data)) + c + crc

    sig = b"\x89PNG\r\n\x1a\n"

    # IHDR: width, height, bit_depth=16, color_type=0(gray), compress=0, filter=0, interlace=0
    ihdr_data = struct.pack(">IIBBBBB", w, h, 16, 0, 0, 0, 0)
    ihdr = make_chunk(b"IHDR", ihdr_data)

    # IDAT: row filter byte (0 = None) + big-endian 16-bit row data
    raw_rows = []
    for row in range(h):
        raw_rows.append(b"\x00")  # filter byte
        raw_rows.append(data[row].byteswap().tobytes())
    raw = b"".join(raw_rows)
    compressed = zlib.compress(raw, 9)
    idat = make_chunk(b"IDAT", compressed)

    iend = make_chunk(b"IEND", b"")

    with open(filepath, "wb") as f:
        f.write(sig + ihdr + idat + iend)

    size_bytes = os.path.getsize(filepath)
    return {
        "path": filepath,
        "width": w,
        "height": h,
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / 1024 / 1024, 2),
    }
