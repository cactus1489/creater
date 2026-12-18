"""Non-personal geometric PNG fixtures, explicitly NOT AI-created imagery."""

import math
from pathlib import Path
import struct
import zlib

from app.image_generator.base import BaseImageProvider, ImageRequest


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def validate_png(path: Path, width: int = 540, height: int = 960) -> None:
    """Validate the RGB PNG contract without installing an imaging library."""
    raw = path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Provider 결과가 PNG 파일이 아닙니다.")
    position, pixels, header, ended = 8, bytearray(), None, False
    while position + 12 <= len(raw):
        size = struct.unpack(">I", raw[position:position + 4])[0]
        kind = raw[position + 4:position + 8]
        end = position + 8 + size
        if end + 4 > len(raw):
            raise ValueError("PNG 데이터가 잘렸습니다.")
        data = raw[position + 8:end]
        crc = struct.unpack(">I", raw[end:end + 4])[0]
        if zlib.crc32(kind + data) & 0xFFFFFFFF != crc:
            raise ValueError("PNG CRC 검증 실패.")
        if kind == b"IHDR":
            header = data
        elif kind == b"IDAT":
            pixels.extend(data)
        elif kind == b"IEND":
            ended = True
            break
        position = end + 4
    if header != struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0) or not ended:
        raise ValueError("PNG 규격이 요청한 크기/RGB 형식과 다릅니다.")
    decoded = zlib.decompress(pixels)
    stride = width * 3 + 1
    if len(decoded) != stride * height or any(decoded[i] > 4 for i in range(0, len(decoded), stride)):
        raise ValueError("PNG 픽셀 데이터 검증 실패.")


class MockImageProvider(BaseImageProvider):
    name = "mock"

    def generate(self, request: ImageRequest, output: Path) -> None:
        width, height = request.width, request.height
        palettes = ((45, 78, 99), (88, 66, 92), (66, 94, 77), (98, 74, 55), (54, 80, 104))
        color = palettes[(request.scene_id - 1) % len(palettes)]
        rows = [bytearray(bytes(min(255, c + y // 40) for c in color) * width) for y in range(height)]

        def rectangle(left, top, right, bottom, fill):
            for y in range(max(0, top), min(height, bottom)):
                rows[y][max(0, left) * 3:min(width, right) * 3] = bytes(fill) * (min(width, right) - max(0, left))

        # A schematic room/window/table/cup, with no people, text or branding.
        rectangle(0, height * 3 // 4, width, height, (47, 52, 59))
        rectangle(50, 90, 260, 360, (177, 208, 210))
        rectangle(149, 90, 161, 360, (228, 227, 215))
        rectangle(50, 220, 260, 232, (228, 227, 215))
        rectangle(45, 570, width - 45, 600, (180, 143, 106))
        rectangle(65, 600, 83, 840, (130, 104, 83))
        rectangle(width - 83, 600, width - 65, 840, (130, 104, 83))
        rectangle(340, 490, 400, 570, (224, 220, 199))
        center = 170 + request.scene_id * 18
        for y in range(430, 550):
            radius = int(math.sqrt(max(0, 60 ** 2 - (y - 490) ** 2)))
            rectangle(center - radius, y, center + radius, y + 1, (202, 172, 92))
        data = b"".join(b"\0" + bytes(row) for row in rows)
        png = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
               + _chunk(b"tEXt", b"Description\0MOCK non-personal test fixture; not an AI-generated scene")
               + _chunk(b"IDAT", zlib.compress(data)) + _chunk(b"IEND", b""))
        with output.open("xb") as stream:
            stream.write(png)
