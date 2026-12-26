"""The look of the boot menu: its colours, its picture, and a drawing of what Limine will make of them.

Limine writes its menu, its editor and its error messages right on top of the picture. So the picture is measured, not
trusted: every text colour has to keep a contrast of 4.5 on every part of it, or the picture is dimmed until it does.

draw() follows Limine's own source (common/menu.c, common/lib/gterm.c, flanterm); vm.py shows the real thing, and
tests/test_boot_client.py compares the two, pixel by pixel.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from onigiri import color as c
from onigiri.boot import helper
from onigiri.errors import BootError, OnigiriError
from onigiri.theme import BUILTIN_DIR, Theme

if TYPE_CHECKING:
    from PIL import Image

READABLE = 4.5  # text on the finished picture
CLEAR = 7.0  # text on the plain background colour; the distance to READABLE is what the picture may use up
MAX_WALLPAPER = 1_900_000  # bytes. The firmware reads slowly, and /boot is small
MAX_TITLE = 40  # Limine shows its menu on screens that have room for 40 letters or more
MARGIN = 40  # the largest that leaves enough room at 800x600, which some firmware falls back to, with text size 2
FONT = Path(__file__).parent / "assets" / "menu-font.f16"
POINT = tuple[float, float]


def pillow() -> Any:
    try:
        from PIL import Image
    except ImportError:
        raise OnigiriError("drawing the boot pictures needs Pillow, which is not installed",
                           "Install python-pillow (Arch), python3-pil (Debian) or pillow (pip).") from None
    return Image


# ---- shapes, shared with splash.py
def turned(points: Iterable[POINT], x: float, y: float, scale: float = 1, *, tilt: float = 0, wide: float = 1,
           high: float = 1) -> list[POINT]:
    """Points around 0,0 stretched, tilted (degrees) and moved to x,y."""
    cos, sin = math.cos(math.radians(tilt)) * scale, math.sin(math.radians(tilt)) * scale
    return [(x + px * wide * cos - py * high * sin, y + px * wide * sin + py * high * cos) for px, py in points]


def _arc(x: float, y: float, radius: float, start: float, end: float, steps: int) -> list[POINT]:
    return [(x + radius * math.cos(start + (end - start) * i / steps), y + radius * math.sin(start + (end - start) * i / steps))
            for i in range(steps + 1)]


def _rice() -> list[POINT]:
    """The outline of a rice ball: a triangle with soft corners and slightly round sides, standing on y = 1."""
    reach, corner, side = 0.68, 0.42, 3.2
    half = reach * math.sqrt(3) / 2
    bulge = math.asin(half / side)
    points: list[POINT] = []
    for middle in (math.radians(90), math.radians(210), math.radians(330)):  # which way each side looks; y points down
        away = reach / 2 - math.sqrt(side ** 2 - half ** 2)
        points += _arc(away * math.cos(middle), away * math.sin(middle), side + corner, middle - bulge, middle + bulge, 24)
        tip = middle + math.radians(60)
        points += _arc(reach * math.cos(tip), reach * math.sin(tip), corner, middle + bulge, tip + math.radians(60) - bulge, 24)
    drop = 1 - max(y for _, y in points)
    return [(x, y + drop) for x, y in points]


RICE = _rice()
TOP = min(y for _, y in RICE)
_KERNEL = [(math.cos(a) * 0.06, math.sin(a) * 0.027) for a in (i * math.tau / 20 for i in range(20))]
# A few single grains, so that the ball looks like rice: x, y, tilt
GRAINS = ((-0.16, -0.62, 35), (0.20, -0.42, -20), (-0.36, -0.12, -50), (0.44, 0.02, 40), (-0.02, -0.16, 10), (-0.62, 0.40, 15),
          (0.66, 0.46, -35), (0.16, -0.78, 60), (-0.52, 0.66, -30), (0.52, 0.72, 20))


def seaweed(width: float = 0.40, top: float = 0.30, bottom: float = 1.1, corner: float = 0.05) -> list[POINT]:
    """The band. It reaches below the ball and is cut to its outline by the caller."""
    pi = math.pi
    return [*_arc(-width + corner, top + corner, corner, pi, 1.5 * pi, 6),
            *_arc(width - corner, top + corner, corner, 1.5 * pi, 2 * pi, 6),
            (width, bottom), (-width, bottom)]


def mask(size: tuple[int, int], points: Sequence[POINT], smooth: int = 4) -> Image.Image:
    """A filled outline with soft edges. Drawn larger and scaled down, only where the shape is."""
    from PIL import ImageDraw

    Image = pillow()
    full = Image.new("L", size)
    left, top = (max(0, math.floor(min(p[i] for p in points)) - 1) for i in (0, 1))
    right, bottom = (min(size[i], math.ceil(max(p[i] for p in points)) + 1) for i in (0, 1))
    if right <= left or bottom <= top:
        return full
    large = Image.new("L", ((right - left) * smooth, (bottom - top) * smooth))
    ImageDraw.Draw(large).polygon([((x - left) * smooth, (y - top) * smooth) for x, y in points], fill=255)
    full.paste(large.reduce(smooth), (left, top))
    return full


def both(a: Image.Image, b: Image.Image) -> Image.Image:
    from PIL import ImageChops

    return ImageChops.multiply(a, b)


_BAYER = (0, 32, 8, 40, 2, 34, 10, 42, 48, 16, 56, 24, 50, 18, 58, 26, 12, 44, 4, 36, 14, 46, 6, 38, 60, 28, 52, 20, 62, 30, 54, 22,
          3, 35, 11, 43, 1, 33, 9, 41, 51, 19, 59, 27, 49, 17, 57, 25, 15, 47, 7, 39, 13, 45, 5, 37, 63, 31, 55, 23, 61, 29, 53, 21)


def gradient(size: tuple[int, int], top: str, bottom: str, start: float = 0, end: float = 1) -> Image.Image:
    """From one colour to the other, without visible steps: a fine regular pattern mixes neighbouring shades.

    The pattern repeats every 8 pixels, which PNG packs into almost nothing (noise would make the file huge).
    """
    Image = pillow()
    width, height = size
    a, b = c.rgb(top), c.rgb(bottom)
    pixels = bytearray()
    for y in range(height):
        t = min(1.0, max(0.0, (y / max(1, height - 1) - start) / max(1e-6, end - start)))
        shade = [p + (q - p) * t for p, q in zip(a, b)]
        for x in range(8):
            offset = (_BAYER[(y % 8) * 8 + x] + 0.5) / 64
            pixels += bytes(min(255, int(v + offset)) for v in shade)
    tile = Image.frombytes("RGB", (8, height), bytes(pixels))
    image = Image.new("RGB", size)
    image.paste(tile, (0, 0))
    done = 8
    while done < width:
        image.paste(image.crop((0, 0, min(done, width - done), height)), (done, 0))
        done *= 2
    return image


# ---- the pictures
def disc(x: float, y: float, radius: float) -> list[POINT]:
    return [(x + math.cos(a) * radius, y + math.sin(a) * radius) for a in (i * math.tau / 120 for i in range(120))]


def _ball(image: Image.Image, x: float, y: float, r: float, rice: Image.Image, grain: str, band: str, wide: float = 1) -> None:
    """A rice ball with its band, painted onto the picture. r is half its height, more or less."""
    Image, size = pillow(), image.size
    outline = mask(size, turned(RICE, x, y, r, wide=wide))
    image.paste(rice, mask=outline)
    for gx, gy, tilt in GRAINS:
        image.paste(Image.new("RGB", size, grain), mask=mask(size, turned(turned(_KERNEL, gx, gy, tilt=tilt), x, y, r, wide=wide)))
    image.paste(Image.new("RGB", size, band), mask=both(mask(size, turned(seaweed(), x, y, r, wide=wide)), outline))


def _hills(size: tuple[int, int], paper: str, ink: str, accent: str) -> Image.Image:
    """Rice balls as far as the eye can see: three rows of soft hills, a low sun, and one ball that wears its seaweed."""
    Image = pillow()
    width, height = size
    unit, dark = height / 1080, c.is_dark(paper)
    aside = min(1.0, width / 1.70 / height)  # narrow screens get the sun and the ball closer to the middle
    tone = lambda amount: c.mix(paper, ink, amount)  # noqa: E731
    image = gradient(size, paper, tone(0.075), 0.1, 0.75)
    for radius, strength in ((196, 0.05), (142, 0.10), (92, 0.34)):
        image.paste(Image.new("RGB", size, c.mix(tone(0.05), accent, strength)),
                    mask=mask(size, disc(width / 2 + 462 * aside * unit, 560 * unit, radius * unit)))
    rows = (  # shade at the top and at the foot, then hills as (x from the middle, top, size)
        (0.105, 0.07, ((-1010, 640, 300), (-590, 560, 380), (-150, 700, 260), (250, 610, 340), (760, 660, 300), (1080, 600, 340))),
        (0.145, 0.09, ((-820, 730, 330), (-330, 790, 250), (90, 760, 300), (980, 740, 330))),
        (0.19, 0.115, ((-1020, 830, 330), (-560, 880, 240), (-140, 900, 230), (300, 930, 220), (1050, 880, 300))),
    )
    for top, foot, hills in rows:
        shade = gradient(size, tone(top), tone(foot), min(y for _, y, _ in hills) / 1080, 1)
        for x, y, r in hills:
            image.paste(shade, mask=mask(size, turned(RICE, width / 2 + x * unit, (y - TOP * r) * unit, r * unit, wide=1.3)))
    rice = gradient(size, tone(0.25), tone(0.19), 0.66, 1)
    _ball(image, width / 2 + 640 * aside * unit, 872 * unit, 172 * unit, rice, tone(0.31), tone(0.05 if dark else 0.42), wide=1.06)
    return image


def _mark(size: tuple[int, int], paper: str, ink: str, accent: str) -> Image.Image:
    """One large rice ball, tone on tone, with the menu written inside it."""
    Image = pillow()
    width, height = size
    unit = height / 1080
    tone = lambda amount: c.mix(paper, ink, amount)  # noqa: E731
    x, y, r = width / 2, 634 * unit, 400 * unit
    image = Image.new("RGB", size, paper)
    rice = gradient(size, tone(0.125), tone(0.085), 0.25, 0.95)
    _ball(image, x, y, r, rice, tone(0.145), tone(0.03 if c.is_dark(paper) else 0.22))
    image.paste(Image.new("RGB", size, c.mix(paper, accent, 0.45)), mask=mask(size, disc(x, y - r * 0.64, r * 0.06)))
    return image


def _plain(size: tuple[int, int], paper: str, ink: str, accent: str) -> Image.Image:
    return pillow().new("RGB", size, paper)


ART = {"hills": _hills, "mark": _mark, "plain": _plain}


def _photo(theme: Theme, size: tuple[int, int], paper: str, dim: float) -> Image.Image:
    """The wallpaper, cut to the screen and moved towards the background colour."""
    from PIL import ImageOps

    from onigiri import images

    value = theme.get("boot.wallpaper")
    path = Path(value).expanduser() if value else theme.wallpaper()
    if path is None:
        raise BootError("the boot menu wants a wallpaper, but this theme has none",
                        "Set boot.wallpaper, or pick another picture: onigiri set boot.menu_style=hills")
    if not path.is_absolute():
        path = (theme.folder or BUILTIN_DIR) / path
    images.check_image(path)
    Image = pillow()
    try:
        with Image.open(path, formats=images.FORMATS) as source:
            source.draft("RGB", size)
            picture = ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, SyntaxError, ValueError) as error:
        raise BootError(f"{path.name} cannot be read: {error}", "Pick another picture.") from None
    flat = Image.new("RGBA", picture.size, paper)
    flat.alpha_composite(picture)
    fitted = ImageOps.fit(flat.convert("RGB"), size, Image.Resampling.LANCZOS)
    return Image.blend(fitted, Image.new("RGB", size, paper), dim)


# ---- readable or not
def worst_contrast(image: Image.Image, colors: Iterable[str]) -> float:
    """The lowest contrast between any of the colours and any part of the picture. A few single pixels may be specks."""
    linear = [c._to_linear(v) for v in range(256)]
    counts = image.getcolors(image.width * image.height)
    shades: dict[float, int] = {}
    for count, (red, green, blue) in counts:
        level = 0.2126 * linear[red] + 0.7152 * linear[green] + 0.0722 * linear[blue]
        shades[level] = shades.get(level, 0) + count
    specks = image.width * image.height // 10_000
    ends = []
    for ordered in (sorted(shades), sorted(shades, reverse=True)):
        seen = 0
        for level in ordered:
            seen += shades[level]
            if seen > specks:
                ends.append(level)
                break
    contrast = lambda a, b: (max(a, b) + 0.05) / (min(a, b) + 0.05)  # noqa: E731
    texts = [c.luminance(color) for color in colors]
    if any(ends[0] < text < ends[1] for text in texts):
        return 1.0  # somewhere in the picture is exactly this shade
    return min(contrast(text, end) for text in texts for end in ends)


def _settle(image: Image.Image, paper: str, colors: Sequence[str]) -> Image.Image:
    """The picture, moved towards the background colour just as far as the text needs."""
    Image = pillow()
    flat = Image.new("RGB", image.size, paper)
    wanted = min(READABLE, worst_contrast(flat, colors))  # a mid-grey background cannot do better than it can
    if worst_contrast(image, colors) >= wanted:
        return image
    low, high = 0.0, 1.0
    for _ in range(6):
        middle = (low + high) / 2
        low, high = (low, middle) if worst_contrast(Image.blend(image, flat, middle), colors) >= wanted else (middle, high)
    return Image.blend(image, flat, high)


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def _pack(image: Image.Image) -> bytes:
    """As PNG, small enough for a quick start. Photos lose a little sharpness until they fit; drawings always do."""
    from PIL import ImageFilter

    data = _png(image)
    for radius in (0.7, 1.2, 2, 4, 8):
        if len(data) <= MAX_WALLPAPER:
            break
        data = _png(image.filter(ImageFilter.GaussianBlur(radius)))
    return data


# ---- what goes to the helper
def system_name() -> str:
    """'c a c h y o s'. The name of the system, set a little wide."""
    try:
        text = Path("/etc/os-release").read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        text = ""
    match = re.search(r'^PRETTY_NAME="?([A-Za-z0-9][A-Za-z0-9 ._-]{0,19})', text, re.M)
    return " ".join((match.group(1).strip() if match else "Linux").lower())


def _title(theme: Theme) -> str:
    value = theme.get("boot.title")
    if value is None:
        return system_name()
    title = " ".join(value.split())
    strange = [ch for ch in title if not re.fullmatch(helper.MENU_OPTIONS["interface_branding"], ch) and ch != " "]
    if strange:
        raise BootError(f"the boot menu cannot show {strange[0]!r} in its title",
                        "Plain letters, digits and signs like . , : - ! ( ) work in boot.title.")
    if len(title) > MAX_TITLE:
        raise BootError(f"the title of the boot menu is too long, only {MAX_TITLE} letters fit on a small screen",
                        "Shorten boot.title.")
    return title


def picture_size(screen: tuple[int, int]) -> tuple[int, int]:
    """As large as the screen, so that Limine does not have to scale. Very large screens get half, which scales cleanly."""
    width, height = screen
    if not (640 <= width <= 16384 and 480 <= height <= 16384):
        return 1920, 1080
    while width * height > 2560 * 1600:
        width, height = width // 2, height // 2
    return width, height


def _roomy(screen: tuple[int, int], scale: int) -> bool:
    """With less than 40 x 16 letters, Limine would show its plain text screen instead."""
    return (screen[0] - 2 * MARGIN) // (9 * scale) >= 40 and (screen[1] - 2 * MARGIN) // (16 * scale) >= 16


def build(theme: Theme, screen: tuple[int, int] = (1920, 1080)) -> dict[str, dict]:
    """{"settings": {name: text}, "files": {name: bytes}} for Limine."""
    get = theme.get
    paper, ink = get("terminal.background"), get("terminal.foreground")
    clear = lambda color, ratio=CLEAR: c.ensure_contrast(color, paper, ratio)  # noqa: E731
    text, accent, hint = clear(ink), clear(get("colors.accent")), clear(get("colors.subtext"))
    bold = clear(c.mix(ink, "#ffffff" if c.is_dark(paper) else "#000000", 0.4))
    ansi = theme.ansi
    normal = [ansi[0], *(clear(color) for color in ansi[1:8])]
    bright = [clear(ansi[8], READABLE), *(clear(color) for color in ansi[9:16])]
    written = [text, bold, accent, hint, *normal[1:], *bright[1:]]  # everything the menu, the editor or an error may use

    size = picture_size(screen)
    style = get("boot.menu_style")
    if style == "wallpaper":
        picture = _photo(theme, size, paper, get("boot.wallpaper_dim"))
    else:
        picture = ART[style](size, paper, ink, get("colors.accent"))
    picture = _settle(picture, paper, written)

    scale = get("boot.text_scale") or (1 if screen[1] < 900 else 2 if screen[1] < 1400 else 3)
    while scale > 1 and not _roomy(screen, scale):
        scale -= 1
    settings = {
        "interface_branding": _title(theme),
        "interface_branding_colour": c.bare(accent),
        "interface_help_hidden": "no" if get("boot.show_help") else "yes",
        "interface_help_colour": c.bare(hint),
        "interface_help_colour_bright": c.bare(accent),
        "term_palette": ";".join(c.bare(color) for color in normal),
        "term_palette_bright": ";".join(c.bare(color) for color in bright),
        "term_background": "ff" + c.bare(paper),  # ff: see-through. The colour counts if the picture cannot be loaded
        "term_foreground": c.bare(text),
        "term_background_bright": c.bare(get("colors.overlay")),
        "term_foreground_bright": c.bare(bold),
        "term_font_size": "8x16",
        "term_font_scale": f"{scale}x{scale}",
        "term_font_spacing": "1",
        "term_margin": str(MARGIN),
        "term_margin_gradient": "0",
        "wallpaper_style": "stretched",
        "backdrop": c.bare(paper),
    }
    return {"settings": settings, "files": {"wallpaper.png": _pack(picture), "font.f16": FONT.read_bytes()}}


# ---- a drawing of the result
class Entry(NamedTuple):
    level: int
    name: str
    comment: str = ""
    open: bool | None = None  # a folder that is open or closed; None for something to start


# What the menu of a CachyOS or Arch machine looks like. vm.py starts the real Limine with the same list.
SAMPLE = (Entry(0, "CachyOS", open=True), Entry(1, "linux-cachyos", "Kernel version: 7.1.2-3-cachyos"),
          Entry(1, "linux-cachyos-lts", "Kernel version: 6.18.9-1-cachyos-lts"), Entry(1, "Snapshots", open=False),
          Entry(0, "EFI fallback", "Default EFI loader"))
SELECTED = 1


class _Screen:
    """The part of Limine's text screen that the menu uses."""

    def __init__(self, canvas: Image.Image, font: bytes, scale: int, spacing: int, margin: int, colors: dict[str, str]):
        self.canvas, self.font, self.scale, self.spacing, self.colors = canvas, font, scale, spacing, colors
        self.image = canvas.copy()
        self.cell = ((8 + spacing) * scale, 16 * scale)
        room = canvas.width - 2 * margin, canvas.height - 2 * margin
        self.cols, self.rows = room[0] // self.cell[0], room[1] // self.cell[1]
        self.origin = tuple(margin + room[i] % self.cell[i] // 2 for i in (0, 1))

    def _glyph(self, char: str) -> Image.Image:
        code = {"►": 0x10, "↑": 0x18, "↓": 0x19}.get(char) or char.encode("cp437", "replace")[0]
        glyph = pillow().new("1", (8 + self.spacing, 16))
        for y, row in enumerate(self.font[code * 16:code * 16 + 16]):
            for x in range(8 + self.spacing):
                on = row >> (7 - x) & 1 if x < 8 else row & 1 and 0xC0 <= code <= 0xDF  # lines continue through the gap
                if on:
                    glyph.putpixel((x, y), 1)
        return glyph.resize(self.cell, 0)

    def write(self, col: int, row: int, *parts: tuple[str, str], inverted: bool = False) -> int:
        """Text parts of (text, colour name). Inverted text shows the picture through its letters, like Limine does."""
        for text, color in parts:
            for char in text:
                if col >= self.cols or row >= self.rows:
                    return col
                box = (self.origin[0] + col * self.cell[0], self.origin[1] + row * self.cell[1])
                area = (*box, box[0] + self.cell[0], box[1] + self.cell[1])
                glyph = self._glyph(char)
                if inverted:
                    cell = pillow().new("RGB", self.cell, self.colors[color])
                    cell.paste(self.canvas.crop(area), mask=glyph)
                    self.image.paste(cell, box)
                else:
                    self.image.paste(self.colors[color], area, glyph)
                col += 1
        return col

    def centred(self, row: int, *parts: tuple[str, str]) -> None:
        self.write((self.cols - sum(len(text) for text, _ in parts)) // 2, row, *parts)


def _canvas(settings: dict[str, str], picture: Image.Image | None, size: tuple[int, int], margin: int) -> Image.Image:
    Image = pillow()
    back, through = "#" + settings["term_background"][-6:], int(settings["term_background"][:2], 16)
    if picture is None:
        return Image.new("RGB", size, back)
    if settings.get("wallpaper_style") == "centered":
        canvas = Image.new("RGB", size, "#" + settings.get("backdrop", "000000"))
        canvas.paste(picture, ((size[0] - picture.width) // 2, (size[1] - picture.height) // 2))
    else:
        canvas = picture if picture.size == size else picture.resize(size, Image.Resampling.NEAREST)
    area = (margin, margin, size[0] - margin, size[1] - margin)
    tint = Image.new("L", size, 0)
    tint.paste(255 - through, area)
    return Image.composite(Image.new("RGB", size, back), canvas, tint)


def draw(look: dict[str, dict], size: tuple[int, int] = (1920, 1080), entries: Sequence[Entry] = SAMPLE,
         selected: int = SELECTED, countdown: str = "5") -> Image.Image:
    """What Limine shows for the result of build(). The bottom lines and rows are counted exactly like in menu.c."""
    Image = pillow()
    settings, files = look["settings"], look["files"]
    picture = Image.open(io.BytesIO(files["wallpaper.png"])).convert("RGB") if files.get("wallpaper.png") else None
    margin = int(settings["term_margin"])
    colors = {"text": settings["term_foreground"], "title": settings["interface_branding_colour"],
              "help": settings["interface_help_colour"], "number": settings["interface_help_colour_bright"],
              "comment": settings["term_palette"].split(";")[6]}
    screen = _Screen(_canvas(settings, picture, size, margin), files.get("font.f16") or FONT.read_bytes(),
                     int(settings["term_font_scale"].split("x")[0]), int(settings["term_font_spacing"]), margin,
                     {name: "#" + value for name, value in colors.items()})
    title = settings["interface_branding"]
    if title:
        screen.centred(1, (title, "title"))
    header = 4 if title else 2
    if settings["interface_help_hidden"] != "yes":
        gap = ("    ", "text")
        screen.centred(header - 1, ("ARROWS", "help"), (" Select", "text"), gap, ("ENTER", "help"), (" Boot", "text"), gap,
                       ("E", "help"), (" Edit", "text"))
        screen.centred(header + 1, ("S", "help"), (" Firmware Setup", "text"), gap, ("B", "help"), (" Blank Entry", "text"))

    lines = []
    for i, entry in enumerate(entries):
        lead = ""
        if entry.level:
            following = next((e.level for e in entries[i + 1:] if e.level <= entry.level), -1)
            lead = "  " * (entry.level - 1) + (" ├" if following == entry.level else " └")
        lead += "   " if entry.open is None and not entry.level else "──►" if entry.open is None else "[-]" if entry.open else "[+]"
        lines.append((lead, f" {entry.name} "))
    longest = max(len(lead + name) for lead, name in lines)
    left = max(1, (screen.cols - longest - 3) // 2)
    first = max(4 + header, (screen.rows - len(lines)) // 2)
    for i, (lead, name) in enumerate(lines):
        col = screen.write(left, first + i, (lead, "text"))
        screen.write(col, first + i, (name, "text"), inverted=i == selected)
    if entries[selected].comment:
        screen.centred(screen.rows - 3, (entries[selected].comment, "comment"))
    screen.centred(screen.rows - 2, ("Booting automatically in ", "help"), (countdown, "number"), ("...", "help"))
    return screen.image
