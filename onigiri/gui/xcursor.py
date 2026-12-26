"""Pictures of mouse cursors, from the Xcursor files that every cursor theme has. Just enough of the format for a preview:
a list of images, each a square of premultiplied ARGB. https://man.archlinux.org/man/Xcursor.3
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from onigiri import fsio
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError
from onigiri.targets.gtk import icon_folders

NAMES = ("left_ptr", "default", "arrow", "top_left_arrow")
_IMAGE = 0xFFFD0002
_LARGEST = 512


@dataclass(frozen=True)
class Picture:
    width: int
    height: int
    hot: tuple[int, int]  # the pixel that points
    size: int  # the size this image was drawn for
    data: bytes  # premultiplied BGRA rows


def parse(data: bytes, wanted: int) -> Picture | None:
    """The image drawn for the size nearest to the wanted one."""
    if data[:4] != b"Xcur" or len(data) < 16:
        return None
    header, _, count = struct.unpack_from("<III", data, 4)
    found = []
    for i in range(min(count, 1024)):
        if header + 12 * i + 12 > len(data):
            break
        kind, size, position = struct.unpack_from("<III", data, header + 12 * i)
        if kind == _IMAGE:
            found.append((abs(size - wanted), -size, position))
    for _, size, position in sorted(found):
        if position + 36 > len(data):
            continue
        width, height, x, y = struct.unpack_from("<IIII", data, position + 16)
        start, length = position + 36, width * height * 4
        if 0 < width <= _LARGEST and 0 < height <= _LARGEST and start + length <= len(data):
            return Picture(width, height, (min(x, width), min(y, height)), -size, data[start:start + length])
    return None


def load(ctx: Ctx, theme: str, size: int) -> Picture | None:
    """The normal arrow of an installed cursor theme."""
    folders = [folder for folder in icon_folders(ctx) if folder.name == theme]
    for path in (Path(folder, "cursors", name) for folder in folders for name in NAMES):
        try:
            picture = parse(fsio.read_bytes(path, 8 * 1024 * 1024) or b"", size)
        except (OnigiriError, OSError, struct.error):
            continue
        if picture:
            return picture
    return None
