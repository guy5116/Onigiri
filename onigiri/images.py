"""Pictures: colours from a wallpaper, thumbnails, and the checks that come before both.

Needs Pillow, which is imported only when a picture is really opened; everything else works without it.

How a palette is made. A small copy of the picture is sorted into a coarse OKLab grid ("tones"). The background takes its
tint from the dominant dark (or light) tones. The accent is the hue that wins on vividness x area x how much it differs
from the rest, where area counts little, so that a red dot in a grey picture beats the grey. The terminal colours keep
their names (red stays red) but share the picture's saturation and lean towards hues that are really in it. Lightness is
always chosen by us, never taken over blindly, because a palette that cannot be read is not a palette.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import math
import os
import stat
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from onigiri import color as c
from onigiri import fsio
from onigiri.errors import OnigiriError, ThemeError

if TYPE_CHECKING:
    from PIL import Image

    from onigiri.ctx import Ctx

MAX_FILE = 64 * 1024 * 1024
MAX_PIXELS = 80_000_000  # room for 8K and three screens in a row; a bomb would need gigabytes. Pillow itself warns at 89
MAX_SIDE = 32_768
FORMATS = ("PNG", "JPEG", "WEBP", "BMP", "GIF", "AVIF")  # Pillow knows many more, some of them old and fragile
MAX_PNG = 20 * 1024 * 1024  # a shared wallpaper above this becomes a JPEG
MAX_THUMBNAILS = 400


# ---- opening
def _pillow() -> Any:
    try:
        from PIL import Image
    except ImportError:
        raise OnigiriError("reading pictures needs Pillow, which is not installed",
                           "Install python-pillow (Arch), python3-pil (Debian) or pillow (pip).") from None
    import warnings

    warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)  # we check sizes ourselves, and refuse
    return Image


def _handle(source: Path | bytes) -> io.IOBase:
    if isinstance(source, bytes):
        if len(source) > MAX_FILE:
            raise ThemeError(f"the picture is larger than {MAX_FILE >> 20} MB")
        return io.BytesIO(source)
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)  # non-blocking: a pipe must not hang us
    except FileNotFoundError:
        raise ThemeError(f"there is no picture at {source}") from None
    except (OSError, ValueError) as error:
        raise ThemeError(f"cannot read {source}: {getattr(error, 'strerror', None) or error}") from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
        os.close(fd)
        raise ThemeError(f"{source} is larger than {MAX_FILE >> 20} MB" if stat.S_ISREG(info.st_mode)
                         else f"{source} is not a file")
    return os.fdopen(fd, "rb")


@contextlib.contextmanager
def _opened(source: Path | bytes) -> Iterator[Image.Image]:
    """The picture with only its header read and its size already checked. Pixels are decoded when first used."""
    Image = _pillow()
    name = "the picture" if isinstance(source, bytes) else str(source)
    with _handle(source) as handle:
        try:
            with Image.open(handle, formats=FORMATS) as image:
                width, height = image.size
                if width < 1 or height < 1 or max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
                    raise ThemeError(f"{name} is too large: {width} x {height} pixels",
                                     f"Make it smaller. Up to {MAX_PIXELS // 1_000_000} megapixels are fine.")
                yield image
        except OnigiriError:
            raise
        except Image.DecompressionBombError:
            raise ThemeError(f"{name} is too large", f"Up to {MAX_PIXELS // 1_000_000} megapixels are fine.") from None
        except Exception as error:  # Pillow raises whatever its plugins stumble over: OSError, SyntaxError, struct.error...
            raise ThemeError(f"{name} is damaged or not a picture Onigiri can read",
                             "PNG, JPEG, WebP, BMP and GIF work, and AVIF if your Pillow knows it.") from error


def check_image(path: Path) -> tuple[int, int]:
    """Width and height, or ThemeError. Looks at the header only, so a bomb never gets the chance to unpack."""
    with _opened(path) as image:
        return image.size


def _rgb(image: Image.Image) -> Image.Image:
    """Plain 8-bit RGB. See-through parts become black."""
    if image.mode.startswith(("I", "F")):  # 16-bit greys: Pillow would clip them to white
        image = image.convert("I").point(lambda v: v * (1 / 257)).convert("L")
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image = image.convert("RGBA")
        flat = _pillow().new("RGB", image.size)
        flat.paste(image, mask=image.getchannel("A"))
        return flat
    return image if image.mode == "RGB" else image.convert("RGB")


# ---- palettes
class Tone(NamedTuple):
    share: float  # part of the picture, all tones together make 1
    L: float
    a: float
    b: float

    @property
    def chroma(self) -> float:
        return math.hypot(self.a, self.b)

    @property
    def hue(self) -> float:
        return math.degrees(math.atan2(self.b, self.a)) % 360


class Hue(NamedTuple):
    """A family of similar colours in the picture."""

    angle: float
    chroma: float  # of its most vivid part
    L: float
    share: float
    score: float


GREY = 0.035  # chroma below this has no colour worth naming
SAMPLE = 480  # pixels along the longer side that are looked at
_GRID = 40  # steps per unit of OKLab


def _tones(image: Image.Image) -> list[Tone]:
    """The picture as a few hundred tones. Counting is left to Pillow; only different colours are converted here."""
    image.draft("RGB", (SAMPLE, SAMPLE))  # JPEG can decode at 1/2, 1/4 or 1/8 size, which is most of the speed
    factor = max(image.size) // SAMPLE
    if factor > 1 and image.mode in ("RGB", "L"):
        image = image.reduce(factor)
    image = _rgb(image)
    if max(image.size) > SAMPLE:
        image.thumbnail((SAMPLE, SAMPLE), _pillow().Resampling.BOX)
    pixels = image.width * image.height
    counts = image.point([v & 0xFC | 2 for v in range(256)] * 3).getcolors(pixels)
    linear = [c._to_linear(v) for v in range(256)]
    cells: dict[tuple[int, int, int], list[float]] = {}
    third = 1 / 3
    for count, (red, green, blue) in counts:
        r, g, b = linear[red], linear[green], linear[blue]
        l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** third
        m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** third
        s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** third
        L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s
        A = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
        B = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
        cell = cells.setdefault((round(L * _GRID), round(A * _GRID), round(B * _GRID)), [0, 0, 0, 0])
        cell[0] += count
        cell[1] += L * count
        cell[2] += A * count
        cell[3] += B * count
    return [Tone(n / pixels, L / n, a / n, b / n) for _, (n, L, a, b) in sorted(cells.items())]


def _turn(a: float, b: float) -> float:
    """Shortest way from hue a to hue b, -180 to 180."""
    return (b - a + 180) % 360 - 180


def _mean(tones: list[Tone]) -> Tone:
    share = sum(t.share for t in tones)
    if not share:
        return Tone(0, 0, 0, 0)
    return Tone(share, *(sum(t.share * t[k] for t in tones) / share for k in (1, 2, 3)))


def _leading(tones: Iterable[Tone], share: float) -> Tone:
    """The mean of the first tones that together fill this share of the picture."""
    taken, total = [], 0.0
    for tone in tones:
        taken.append(tone)
        total += tone.share
        if total >= share:
            break
    return _mean(taken)


def _hues(tones: list[Tone]) -> list[Hue]:
    """The colours that make this picture what it is, strongest first."""
    colourful = [t for t in tones if t.chroma >= GREY]
    if not colourful:
        return []
    whole = _mean(tones)
    step, reach = 6, 18
    wheel = [0.0] * (360 // step)
    for t in colourful:
        for i in range(-(reach // step), reach // step + 1):
            slot = int(t.hue // step + i) % len(wheel)
            # squared, or a large pale sky hides the small orange boat next to it on the wheel
            wheel[slot] += t.share * t.chroma ** 2 * max(0.0, 1 - abs(_turn(t.hue, slot * step + step / 2)) / reach)
    found = []
    for i, height in enumerate(wheel):
        if not height or height < wheel[i - 1] or height <= wheel[(i + 1) % len(wheel)]:
            continue
        family = sorted((t for t in colourful if abs(_turn(t.hue, i * step + step / 2)) <= reach), key=lambda t: -t.chroma)
        share = sum(t.share for t in family)
        vivid = _leading(family, share / 3)  # stands for the family; the rest is shade and haze
        if share < 0.0004 or vivid.chroma < GREY:
            continue
        distinct = math.hypot(vivid.a - whole.a, vivid.b - whole.b)
        score = vivid.chroma * share ** 0.3 * (0.3 + min(1.0, distinct / 0.12))
        found.append(Hue(vivid.hue, vivid.chroma, vivid.L, share, score))
    return sorted(found, key=lambda h: -h.score)


def _ground(tones: list[Tone], dark: bool) -> tuple[float, float, float]:
    """Lightness, chroma and hue of the background: the picture's own shadows (or lights), made calm enough to read on."""
    near = _mean([t for t in tones if (t.L < 0.42 if dark else t.L > 0.82)])
    if near.share < 0.04:  # no real shadows in there: take the darkest quarter of what there is
        near = _leading(sorted(tones, key=lambda t: t.L if dark else -t.L), 0.25)._replace(L=0.24 if dark else 0.96)
    if dark:
        return max(0.135, min(0.215, near.L * 0.8)), min(0.032, near.chroma * 0.6), near.hue
    return max(0.945, min(0.985, near.L)), min(0.016, near.chroma * 0.5), near.hue


def _pull(anchor: float, hues: list[Hue]) -> float:
    """Bend a colour's usual hue towards one the picture really has, but never so far that it changes its name."""
    if not hues:
        return anchor
    close = [h for h in hues if abs(_turn(anchor, h.angle)) <= 25 and h.score > 0.01]
    turn = _turn(anchor, close[0].angle) if close else _turn(anchor, hues[0].angle) * 0.06
    return anchor + max(-12.0, min(12.0, turn))


# Terminal colours 1 to 6 in their order: hue, lightness in dark themes, lightness in light ones. Yellow has to be lighter than
# blue to look like yellow at all.
_ANSI = {"red": (24, 0.70, 0.55), "green": (145, 0.77, 0.56), "yellow": (84, 0.82, 0.60), "blue": (254, 0.72, 0.54),
         "magenta": (328, 0.73, 0.56), "cyan": (200, 0.79, 0.57)}


def palette(path: Path, mode: str | None = None) -> dict[str, str]:
    """All colours of a theme, ready for Theme.with_values. The same picture always gives the same colours.

    mode is "dark", "light" or None to go by the picture: only really bright ones become light themes.
    """
    if mode not in (None, "dark", "light"):
        raise ThemeError(f"{mode!r} is not a mode", "Use dark or light.")
    with _opened(path) as image:
        tones = _tones(image)
    hues = _hues(tones)
    dark = mode == "dark" if mode else _mean(tones).L < 0.7

    level, tint, tint_hue = _ground(tones, dark)
    up = 1 if dark else -1

    def shade(step: float, chroma: float = 1.0) -> str:
        """A step from the background towards the text, in the background's own tint."""
        return c.from_oklch(level + up * step, tint * chroma, tint_hue)

    background = shade(0)
    readable = lambda value, ratio: c.ensure_contrast(value, background, ratio)  # noqa: E731
    text = readable(c.from_oklch(0.935 if dark else 0.24, min(0.014, tint) if dark else min(0.03, tint * 2), tint_hue), 7)

    if hues:
        first = hues[0]
        strength = min(1.0, first.score / 0.016) ** 2  # a hint of colour in a grey picture stays a hint
        chroma = min(0.17, max(0.10, first.chroma * 1.1)) * strength + 0.02 * (1 - strength)
        L = max(0.68, min(0.82, first.L)) if dark else max(0.47, min(0.56, first.L))
        L += (1 - strength) * 0.12 * up
        hue = first.angle
    else:
        chroma, hue, L = min(0.01, tint), tint_hue, 0.88 if dark else 0.32
    accent = readable(c.from_oklch(L, chroma, hue), 4.5)

    other = next((h for h in hues[1:] if abs(_turn(hue, h.angle)) >= 40 and h.score > max(0.01, 0.12 * hues[0].score)), None)
    if other:
        second = c.from_oklch(max(0.70, min(0.82, other.L)) if dark else max(0.42, min(0.54, other.L)),
                              max(0.07, min(0.14, other.chroma)), other.angle)
    else:  # one colour only: a neighbour of it, calmer
        second = c.from_oklch(0.80 if dark else 0.46, chroma * 0.6, hue + (45 if 20 < hue < 230 else -45))

    vivid = max(0.075, min(0.135, 0.05 + chroma * 0.55))
    ansi = {name: readable(c.from_oklch(light if dark else shady, vivid * (0.85 if name == "cyan" else 1),
                                        _pull(anchor, hues)), 4)
            for name, (anchor, light, shady) in _ANSI.items()}
    surface, overlay, border = (0.04, 0.085, 0.18) if dark else (0.03, 0.07, 0.17)
    colors = {
        "background": background, "text": text, "accent": accent,
        "surface": shade(surface, 1.1), "overlay": shade(overlay, 1.2), "border": shade(border, 1.4),
        "muted": readable(shade(0.40 if dark else 0.38, 1.5), 3.6),
        "subtext": readable(shade(0.62 if dark else 0.55, 1.2), 4.6),
        "accent_text": c.readable_on(accent, *((background, text) if dark else (text, background))),
        "secondary": readable(second, 4.5),
        "success": ansi["green"], "warning": ansi["yellow"], "error": ansi["red"], "info": ansi["blue"],
    }
    terminal = [colors["overlay"], *ansi.values(), colors["subtext"],
                colors["muted"], *(readable(c.adjust(value, lightness=0.07 * up), 4) for value in ansi.values()), text]
    return {**{f"colors.{k}": v for k, v in colors.items()}, **{f"terminal.color{i}": v for i, v in enumerate(terminal)}}


# ---- copies
def _upright(image: Image.Image) -> Image.Image:
    """Phones store the picture as the sensor saw it plus a note on how to turn it."""
    if image.getexif().get(0x0112, 1) == 1:
        return image
    from PIL import ImageOps

    return ImageOps.exif_transpose(image)


def clean_copy(source: Path | bytes) -> tuple[bytes, str]:
    """The picture encoded afresh, and its file ending: "jpg" or "png".

    For pictures that travel between people. Only the pixels survive: no GPS position, camera, comments or colour profile,
    and nothing that was hidden in or behind a crafted file. JPEGs keep their quality settings, so they do not get worse.
    """
    with _opened(source) as image:
        out = io.BytesIO()
        lossy = image.format in ("JPEG", "MPO", "WEBP", "AVIF")  # these come from photos, which are huge as PNG
        upright = _upright(image)
        if upright is image and image.format == "JPEG" and image.mode in ("RGB", "L"):
            image.load()
            image.info = {}
            image.save(out, "JPEG", quality="keep")
            return out.getvalue(), "jpg"
        plain = _rgb(upright)
        plain.info = {}
        if not lossy:
            plain.save(out, "PNG", compress_level=5)
            if out.tell() <= MAX_PNG:
                return out.getvalue(), "png"
            out = io.BytesIO()
        plain.save(out, "JPEG", quality=95, subsampling=0)
        return out.getvalue(), "jpg"


def thumbnail(ctx: Ctx, path: Path, width: int) -> Path | None:
    """A small PNG of the picture, from the cache if it was made before. None if there is no way to show it."""
    try:
        info = path.stat()
        key = hashlib.sha256(f"{path.absolute()}\0{info.st_mtime_ns}\0{info.st_size}\0{width}".encode(errors="surrogateescape"))
        cached = ctx.own_cache / "thumbnails" / f"{key.hexdigest()[:32]}.png"
        if cached.is_file():
            os.utime(cached)  # recently used ones are pruned last
            return cached
        with _opened(path) as image:
            small = (max(1, width), max(1, width) * 2)
            image.draft("RGB", small)
            image = _rgb(_upright(image))
            image.thumbnail(small, reducing_gap=2.0)
            image.info = {}
            out = io.BytesIO()
            image.save(out, "PNG")
        fsio.atomic_write(cached, out.getvalue())
        _prune(cached.parent)
        return cached
    except (OnigiriError, OSError, ValueError):
        return None


def _prune(folder: Path) -> None:
    aged = []
    for entry in os.scandir(folder):
        with contextlib.suppress(FileNotFoundError):  # another Onigiri may be tidying up as well
            aged.append((entry.stat().st_mtime, entry.path))
    for _, old in sorted(aged)[:-MAX_THUMBNAILS]:
        with contextlib.suppress(OSError):
            os.unlink(old)
