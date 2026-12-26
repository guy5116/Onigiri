"""The splash: what moves while the computer starts.

Every style is drawn once, as a short row of small pictures; Plymouth only shows one after the other. That costs the
starting computer next to nothing, and no style needs a line of script of its own. All pictures end up in the boot image,
so they are cut to the part that moves, at most 60 of them, and they are the same for the same theme.

Measures are pixels on a screen 1080 pixels high; the splash scales with the real one.
"""

from __future__ import annotations

import io
import math
import random
import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

from onigiri import color as c
from onigiri.boot.menu import GRAINS, POINT, RICE, both, disc, gradient, mask, pillow, seaweed, turned
from onigiri.errors import BootError
from onigiri.theme import Theme

if TYPE_CHECKING:
    from PIL import Image

FPS = 25  # Plymouth redraws 50 times a second, so every picture stays for exactly two of them
MAX_FRAMES = 60
MAX_BYTES = 1_500_000


# ---- movement: all of these go from 0 to 1
def _clamp(t: float) -> float:
    return max(0.0, min(1.0, t))


def _smooth(t: float) -> float:
    t = _clamp(t)
    return t * t * (3 - 2 * t)


def _settle(t: float) -> float:
    """Fast at first, then slower."""
    return 1 - (1 - _clamp(t)) ** 3


def _spring(t: float) -> float:
    """Shoots a little past the end and comes back."""
    t = _clamp(t) - 1
    return 1 + 2.7 * t ** 3 + 1.7 * t ** 2


class Colors:
    """The few shades a splash needs, readable on its background in dark and in light themes."""

    def __init__(self, theme: Theme):
        self.back = theme.get("terminal.background")  # the same as the boot menu, so that nothing flashes in between
        self.dark = c.is_dark(self.back)
        self.text = c.ensure_contrast(theme.get("terminal.foreground"), self.back, 7)
        self.accent = c.ensure_contrast(theme.get("colors.accent"), self.back, 3)
        self.second = c.ensure_contrast(theme.get("colors.secondary"), self.back, 3)
        self.bottom = self.tone(0.05)
        self.rice = c.mix(self.text, "#ffffff", 0.45) if self.dark else c.mix(self.back, "#ffffff", 0.75)
        self.outline = None if self.dark else self.tone(0.82)  # white rice on white paper needs a line around it
        self.band = self.tone(0.17) if self.dark else self.tone(0.82)

    def tone(self, amount: float) -> str:
        return c.mix(self.back, self.text, amount)


class Cel:
    """One see-through picture of the animation."""

    def __init__(self, size: tuple[int, int]):
        self.image = pillow().new("RGBA", size)

    def fill(self, points: Sequence[POINT], color: str, opacity: float = 1) -> Image.Image:
        shape = mask(self.image.size, points)
        self.stamp(shape, color, opacity)
        return shape

    def paint(self, points: Sequence[POINT], color: str, inside: Image.Image, opacity: float = 1) -> None:
        """Colour on something that is already there. Its outline stays as it is, so no light rim shows through."""
        shape = both(mask(self.image.size, points), inside.point([0] + [255] * 255))
        colors = self.image.convert("RGB")
        colors.paste(color, (0, 0, *self.image.size), shape.point([round(v * opacity) for v in range(256)]))
        colors.putalpha(self.image.getchannel("A"))
        self.image = colors

    def stamp(self, shape: Image.Image, color: str, opacity: float = 1) -> None:
        if opacity <= 0:
            return
        layer = pillow().new("RGBA", self.image.size, color)
        layer.putalpha(shape if opacity >= 1 else shape.point([round(v * opacity) for v in range(256)]))
        self.image.alpha_composite(layer)

    def fade(self, amount: float) -> Cel:
        if amount < 1:
            alpha = self.image.getchannel("A").point([round(v * _clamp(amount)) for v in range(256)])
            self.image.putalpha(alpha)
        return self


def _capsule(x1: float, y1: float, x2: float, y2: float, radius: float) -> list[POINT]:
    """A line with round ends."""
    angle = math.atan2(y2 - y1, x2 - x1)
    ends = ((x2, y2, angle - math.pi / 2), (x1, y1, angle + math.pi / 2))
    return [(x + math.cos(start + i * math.pi / 16) * radius, y + math.sin(start + i * math.pi / 16) * radius)
            for x, y, start in ends for i in range(17)]


# ---- the styles. Each yields its pictures; the number returned at the end says from which one on they repeat.
Style = Callable[[Colors], Iterator[Cel]]


def _onigiri(k: Colors) -> Iterator[Cel]:
    """A rice ball drops in, puts its seaweed on, gets its plum and hops for joy."""
    size, middle, ground, r = (320, 390), 160, 372, 100

    def ball(height: float, squash: float, band: float, plum: float, tilt: float = 0) -> Cel:
        cel = Cel(size)
        wide, high = 1 + squash * 0.8, 1 - squash
        near = 1 - _clamp(height / 175)
        shadow = turned(disc(0, 0, 1), middle, ground + 4, 1, wide=(62 + 38 * near) * wide, high=5 + 4 * near)
        cel.fill(shadow, k.tone(0.12), 0.35 + 0.65 * near)

        def place(points: Sequence[POINT], grow: float = 1) -> list[POINT]:
            # stretched and tilted around the foot, so that it never sinks into the ground
            feet = [(x * grow, (y - 1) * grow + (grow - 1) * 0.9) for x, y in points]
            return turned(feet, middle, ground - height, r, tilt=tilt, wide=wide, high=high)

        if k.outline:
            cel.fill(place(RICE, 1.055), k.outline)
        rice = cel.fill(place(RICE), k.rice)
        grain = c.mix(k.rice, k.tone(0.5), 0.28)
        kernel = turned(disc(0, 0, 1), 0, 0, 1, wide=0.055, high=0.026)
        for x, y, turn in GRAINS:
            cel.paint(place(turned(kernel, x, y, tilt=turn)), grain, rice)
        if band > 0:
            cel.paint(place(seaweed(width=0.42, top=1.05 - 0.77 * band, corner=0.06)), k.band, rice)
        if plum > 0:
            cel.paint(place(disc(0, -0.13, 0.17 * plum)), k.accent, rice)
        return cel

    # drops in, wobbles, gets dressed
    for i in range(20):
        fall = 1 - _clamp(i / 7) ** 2
        after = i - 7
        squash = 0.20 * math.cos(after * 0.95) * math.exp(-after * 0.28) if after >= 0 else -0.07 * _clamp(i / 5)
        yield ball(165 * fall, squash, _settle((i - 9) / 7), _spring((i - 13) / 6)).fade((i + 1) / 4)
    # crouch, hop, land, rest
    for i in range(40):
        jump = _clamp((i - 6) / 13)
        height = 58 * 4 * jump * (1 - jump)
        if i < 6:
            squash = 0.11 * math.sin(math.pi / 2 * _smooth(i / 5))
        elif i < 19:
            squash = 0.11 - 0.17 * _smooth((i - 5) / 3) if i < 9 else -0.06 + 0.04 * _smooth((i - 9) / 9)
        else:
            squash = 0.14 * math.cos((i - 19) * 0.85) * math.exp(-(i - 19) * 0.27) * (1 - _smooth((i - 32) / 7))
        yield ball(height, squash, 1, 1, tilt=5 * math.sin(math.tau * jump) * math.sin(math.pi * jump))


def _grains(k: Colors) -> Iterator[Cel]:
    """Single grains rain down and pile up to a rice ball; then a warm light wanders over it."""
    size, x0, y0, r = (340, 420), 170, 268, 118
    rng = random.Random("onigiri")
    outline = mask((400, 400), turned(RICE, 200, 200, 160))
    band = mask((400, 400), turned(seaweed(), 200, 200, 160))
    kernel = turned(disc(0, 0, 1), 0, 0, 1, wide=0.105, high=0.052)
    grains = []
    rows = 15
    for row in range(rows):
        y = 0.92 - row * 0.128
        for col in range(-6, 7):
            x = (col + row % 2 / 2) * 0.225 + rng.uniform(-0.018, 0.018)
            spot = (round(200 + x * 160 * 1.07), round(200 + y * 160 * 1.03))
            if not (0 <= spot[0] < 400 and 0 <= spot[1] < 400 and outline.getpixel(spot) > 128):
                continue
            start = row * 1.15 + rng.uniform(0, 4.5)
            grains.append((x, y, rng.uniform(-38, 38), start, band.getpixel(spot) > 128))

    def frame(time: float, light: float | None) -> Cel:
        cel = Cel(size)
        for x, y, turn, start, dark in grains:
            t = (time - start) / 9
            if t <= 0:
                continue
            fall = (1 - _settle(t)) * 200
            shade = k.tone(0.34 if k.dark else 0.80) if dark else k.rice if k.dark else k.tone(0.36)
            if light is not None:
                glow = max(0.0, 1 - abs((x - y * 0.55) - light) / 0.42)
                shade = c.mix(shade, k.accent, _smooth(glow) * (0.95 if not dark else 0.55))
            cel.fill(turned(kernel, x0 + x * r, y0 + y * r - fall, r, tilt=turn + (1 - _settle(t)) * 90), shade, _clamp(t * 4))
        return cel

    for i in range(32):
        yield frame(i, None)
    for i in range(28):
        yield frame(99, -2.0 + 4.0 * i / 28)


def _ring(k: Colors) -> Iterator[Cel]:
    """A ring that chases its own tail."""
    size, x, y, r, thick = (180, 180), 90, 90, 58, 5.5

    def frame(t: float) -> Cel:
        cel = Cel(size)
        cel.stamp(_hollow(size, disc(x, y, r + 2), disc(x, y, r - 2)), k.tone(0.14))
        head = math.tau * (1.2 * t + 0.80 * _smooth(t * 2)) + 0.5  # two whole turns, so that the end meets the start
        tail = math.tau * (1.2 * t + 0.80 * _smooth(t * 2 - 1))
        steps = max(2, round((head - tail) * 24))
        angles = [tail + (head - tail) * i / steps for i in range(steps + 1)]

        def cap(at: float, turn: float) -> list[POINT]:
            return [(x + math.cos(at) * r + math.cos(at + turn + b) * thick, y + math.sin(at) * r + math.sin(at + turn + b) * thick)
                    for b in (i * math.pi / 12 for i in range(1, 12))]

        outer = [(x + math.cos(a) * (r + thick), y + math.sin(a) * (r + thick)) for a in angles]
        inner = [(x + math.cos(a) * (r - thick), y + math.sin(a) * (r - thick)) for a in reversed(angles)]
        cel.fill(outer + cap(head, 0) + inner + cap(tail, math.pi), k.accent)
        return cel

    for i in range(8):
        yield frame(0).fade(_smooth(i / 8))
    for i in range(45):
        yield frame(i / 45)


def _dots(k: Colors) -> Iterator[Cel]:
    """Three beads that jump one after the other."""
    size, ground, r = (240, 130), 96, 13
    shades = (k.accent, k.text, k.second)

    def frame(t: float) -> Cel:
        cel = Cel(size)
        for i, shade in enumerate(shades):
            phase = (t - i * 0.12) % 1
            jump = _clamp(phase / 0.46)
            height = 52 * 4 * jump * (1 - jump)
            landed = (phase - 0.46) / 0.54
            squash = 0.24 * math.sin(math.pi * _clamp(landed / 0.22)) if landed > 0 else -0.06 * math.sin(math.pi * jump)
            x = 120 + (i - 1) * 50
            near = 1 - height / 52
            cel.fill(turned(disc(0, 0, 1), x, ground + r + 5, 1, wide=8 + 5 * near, high=2.4), k.tone(0.13), 0.4 + 0.6 * near)
            cel.fill(turned(disc(0, -1, 1), x, ground + r - height, r, wide=1 + squash * 0.8, high=1 - squash), shade)
        return cel

    for i in range(6):
        yield frame(0.999).fade(_smooth(i / 6))
    for i in range(35):
        yield frame(i / 35)


def _hollow(size: tuple[int, int], outer: Sequence[POINT], inner: Sequence[POINT]) -> Image.Image:
    from PIL import ImageChops

    return ImageChops.subtract(mask(size, outer), mask(size, inner))


def _pulse(k: Colors) -> Iterator[Cel]:
    """A small rice ball that sends out calm waves in its own shape."""
    size, x, y, r = (400, 400), 200, 205, 40

    def frame(t: float, strength: float = 1) -> Cel:
        cel = Cel(size)
        for wave in range(3):
            p = (t + wave / 3) % 1
            reach, thick = r * (1.0 + 3.2 * _settle(p) ** 1.2), 1.4 + 3.2 * (1 - p)
            cel.stamp(_hollow(size, turned(RICE, x, y, reach + thick / 2), turned(RICE, x, y, reach - thick / 2)), k.accent,
                      0.75 * (1 - p) ** 1.5 * _clamp(p * 8) * strength)
        beat = 1 + 0.07 * max(0.0, math.cos(math.tau * 3 * t)) ** 3
        ball = cel.fill(turned(RICE, x, y, r * beat), k.accent)
        cel.paint(turned(seaweed(width=0.36, top=0.36, corner=0.07), x, y, r * beat), c.mix(k.back, k.accent, 0.18), ball)
        return cel

    for i in range(8):
        yield frame(0, 0).fade(_smooth(i / 8)) if i < 6 else frame(0, (i - 5) / 3)
    for i in range(51):
        yield frame(i / 51)


def _minimal(k: Colors) -> Iterator[Cel]:
    """Nothing but a thin line with a light that travels along."""
    width, half = 320, 1.75

    def frame(t: float) -> Cel:
        cel = Cel((width + 8, 12))
        track = cel.fill(_capsule(4 + half, 6, width + 4 - half, 6, half), k.tone(0.16))
        centre = 4 - 90 + (width + 180) * (t * 0.35 + _smooth(t) * 0.65)
        for reach, strength in ((78, 0.35), (62, 0.45), (44, 1)):
            light = mask(cel.image.size, _capsule(centre - reach, 6, centre + reach, 6, half + 1))
            cel.stamp(both(track, light), k.accent, strength)
        return cel

    for i in range(6):
        yield frame(0).fade(_smooth(i / 6))
    for i in range(42):
        yield frame(i / 42)


# style: (drawing, first picture that repeats, height on the screen)
STYLES: dict[str, tuple[Style, int, float]] = {
    "onigiri": (_onigiri, 20, 0.42), "grains": (_grains, 32, 0.42), "ring": (_ring, 8, 0.45), "dots": (_dots, 6, 0.46),
    "pulse": (_pulse, 8, 0.43), "minimal": (_minimal, 6, 0.5),
}


def _trim(cels: Sequence[Image.Image]) -> tuple[list[Image.Image], float]:
    """All pictures cut to the area that is used by any of them, and how far (down) that moved their middle.

    Left and right lose the same, so that the middle of the screen stays the middle of the picture.
    """
    from PIL import ImageChops

    width, height = cels[0].size
    used = pillow().new("L", (width, height))
    for cel in cels:
        used = ImageChops.lighter(used, cel.getchannel("A"))
    left, top, right, bottom = used.getbbox() or (0, 0, width, height)
    side = min(left, width - right)
    return [cel.crop((side, top, width - side, bottom)) for cel in cels], (top + bottom - height) / 2


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def _bullet(k: Colors) -> bytes:
    """Dots of a password are tiny rice balls. The helper puts one every 16 pixels, so they are a little narrower."""
    cel = Cel((16, 16))
    cel.fill(turned(RICE, 8, 8.4, 6.2), k.accent)
    return _png(cel.image)


def _title(theme: Theme) -> str:
    """Plymouth gets plain letters only; accents are dropped, everything else is refused rather than silently lost."""
    value = theme.get("boot.splash_title") or ""
    title = " ".join("".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch)).split())
    if not re.fullmatch(r"[A-Za-z0-9 ._-]{0,40}", title):
        raise BootError("boot.splash_title has signs that the splash cannot show",
                        "Up to 40 plain letters, digits, spaces and . _ - work.")
    return title


def build(theme: Theme) -> dict[str, dict]:
    """{"params": {...}, "files": {name: bytes}} for the helper."""
    k = Colors(theme)
    style, progress = theme.get("boot.splash_style"), theme.get("boot.splash_progress")
    draw, loop_from, height = STYLES[style]
    if style == "minimal" and progress:  # the progress bar is the line, a second one would only disturb
        cels, loop_from, shift = [pillow().new("RGBA", (2, 2))], 0, 0.0
    else:
        cels, shift = _trim([cel.image for cel in draw(k)])
    files = {f"frame-{i:03}.png": _png(cel) for i, cel in enumerate(cels)}
    files["bullet.png"] = _bullet(k)
    if len(cels) > MAX_FRAMES or sum(map(len, files.values())) > MAX_BYTES:
        raise BootError(f"the animation {style} came out too large for the boot image")  # a mistake of ours, not of the theme
    params = {
        "fps": max(1, min(50, round(FPS * theme.get("boot.splash_speed")))),
        "frames": len(cels),
        "loop_from": loop_from,
        "frame_x": 0.5,
        "frame_y": round(height + shift / 1080, 4),
        "background": k.back,
        "background_bottom": k.bottom,
        "text": k.text,
        "accent": k.accent,
        "design_height": 1080,
        "title": _title(theme),
        "progress": bool(progress),
    }
    return {"params": params, "files": files}


# ---- what it will look like
def compose(look: dict[str, dict], size: tuple[int, int], font: str | None = None) -> Iterator[Image.Image]:
    """Every picture of the animation on a whole screen. The places are those of the script in helper.py.

    font is the file for the title; Plymouth uses the font called "Sans".
    """
    from PIL import ImageDraw, ImageFont

    Image, params = pillow(), look["params"]
    width, height = size
    scale = min(4.0, min(size) / params["design_height"])
    scaled = lambda pixels: max(1, int(pixels * scale + 0.5))  # noqa: E731
    screen = gradient(size, params["background"], params["background_bottom"])
    draw = ImageDraw.Draw(screen)

    cels = []
    for i in range(params["frames"]):
        with Image.open(io.BytesIO(look["files"][f"frame-{i:03}.png"])) as cel:
            cels.append(cel.convert("RGBA").resize((scaled(cel.width), scaled(cel.height)), Image.Resampling.BILINEAR))
    x, y = width * params["frame_x"], height * params["frame_y"]
    if params["title"]:
        try:
            letters = ImageFont.truetype(font, scaled(26)) if font else ImageFont.load_default(scaled(26))
        except OSError:
            letters = ImageFont.load_default(scaled(26))
        middle = min(y + cels[0].height / 2 + scaled(44), height * 0.76)
        draw.text((x, middle), params["title"], params["text"], letters, anchor="mm")
    bar, thick = scaled(320), scaled(3)
    left, top = int(width / 2 - bar / 2), int(height * (0.2 if params["frame_y"] > 0.62 else 0.82))
    if params["progress"]:
        draw.rectangle((left, top, left + bar - 1, top + thick - 1), c.mix(params["background_bottom"], params["accent"], 0.25))
    for i, cel in enumerate(cels):
        picture = screen.copy()
        picture.paste(cel, (int(x - cel.width / 2), int(y - cel.height / 2)), cel)
        done = bar * (i + 1) // len(cels)
        if params["progress"] and done:
            ImageDraw.Draw(picture).rectangle((left, top, left + done - 1, top + thick - 1), params["accent"])
        yield picture
