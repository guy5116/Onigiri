"""Colour maths. Colours are '#rrggbb' strings everywhere; mixing happens in OKLab so it looks even."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from functools import lru_cache

_HEX6 = re.compile(r"#[0-9a-f]{6}\Z")
_HEX = re.compile(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")


def normalize(value: str) -> str:
    """'#ABC', 'abc' and '#aabbcc' all become '#aabbcc'. Raises ValueError for anything else."""
    match = _HEX.match(value.strip()) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"not a colour: {value!r} (use #rrggbb)")
    digits = match.group(1).lower()
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return "#" + digits


def is_color(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX6.match(value))


def rgb(color: str) -> tuple[int, int, int]:
    c = normalize(color)
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def from_rgb(r: float, g: float, b: float) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in (r, g, b))


def bare(color: str) -> str:
    """'rrggbb' without the '#', for formats that want it that way."""
    return normalize(color)[1:]


def with_alpha(color: str, alpha: float) -> str:
    """'#rrggbbaa'."""
    return normalize(color) + f"{max(0, min(255, round(alpha * 255))):02x}"


def sgr(color: str, *, background: bool = False) -> str:
    """The number part of a truecolor escape: '38;2;r;g;b'."""
    r, g, b = rgb(color)
    return f"{48 if background else 38};2;{r};{g};{b}"


def _to_linear(v: float) -> float:
    v /= 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _from_linear(v: float) -> float:
    v = max(0.0, min(1.0, v))
    return 255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055)


def oklab(color: str) -> tuple[float, float, float]:
    r, g, b = (_to_linear(v) for v in rgb(color))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


def _oklab_linear(L: float, a: float, b: float) -> tuple[float, float, float]:
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (
        4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s,
    )


def from_oklab(L: float, a: float, b: float) -> str:
    return from_rgb(*(_from_linear(v) for v in _oklab_linear(L, a, b)))


def oklch(color: str) -> tuple[float, float, float]:
    """(lightness 0-1, chroma 0-~0.37, hue in degrees)."""
    L, a, b = oklab(color)
    return L, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def from_oklch(L: float, chroma: float, hue: float) -> str:
    """Out-of-range colours lose chroma, not hue or lightness, until they fit the screen."""
    L = max(0.0, min(1.0, L))
    rad = math.radians(hue)

    def fits(c: float) -> bool:
        return all(-1e-4 <= v <= 1 + 1e-4 for v in _oklab_linear(L, c * math.cos(rad), c * math.sin(rad)))

    if not fits(chroma):
        low, high = 0.0, chroma
        for _ in range(18):
            mid = (low + high) / 2
            low, high = (mid, high) if fits(mid) else (low, mid)
        chroma = low
    return from_oklab(L, chroma * math.cos(rad), chroma * math.sin(rad))


def mix(a: str, b: str, amount: float) -> str:
    """0 gives a, 1 gives b."""
    amount = max(0.0, min(1.0, amount))
    if amount == 0:
        return normalize(a)
    if amount == 1:
        return normalize(b)
    return from_oklab(*(x + (y - x) * amount for x, y in zip(oklab(a), oklab(b))))


def adjust(color: str, *, lightness: float = 0.0, chroma: float = 1.0, hue: float = 0.0) -> str:
    """Shift lightness (added), scale chroma, turn the hue."""
    L, c, h = oklch(color)
    return from_oklch(L + lightness, c * chroma, h + hue)


@lru_cache(4096)
def luminance(color: str) -> float:
    r, g, b = (_to_linear(v) for v in rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def is_dark(color: str) -> bool:
    return luminance(color) < 0.18


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio, 1 to 21."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def readable_on(background: str, dark: str = "#000000", light: str = "#ffffff") -> str:
    """Whichever of the two reads better on this background. Black or white always reaches 4.5."""
    return dark if contrast(dark, background) >= contrast(light, background) else light


def text_on(background: str, *preferred: str) -> str:
    """The first of these colours that is readable on the background. If none is, the best one, made lighter or darker."""
    best = max(preferred, key=lambda color: contrast(color, background))
    return next((color for color in preferred if contrast(color, background) >= 4.5), None) or ensure_contrast(best, background)


def _lighter_and_darker(color: str, lighter_first: bool) -> Iterator[str]:
    """The colour itself, then ever further away from it in both directions."""
    yield normalize(color)
    L, c, h = oklch(color)
    for step in range(1, 51):
        for shift in (step * 0.02, -step * 0.02) if lighter_first else (-step * 0.02, step * 0.02):
            if -0.02 < L + shift < 1.02:
                yield from_oklch(L + shift, c, h)


@lru_cache(4096)
def ensure_contrast(color: str, background: str, ratio: float = 4.5) -> str:
    """The nearest colour of the same hue, lighter or darker, that is readable on the background."""
    best = normalize(color)
    for candidate in _lighter_and_darker(color, is_dark(background)):
        if contrast(candidate, background) >= ratio:
            return candidate
        best = max(best, candidate, key=lambda one: contrast(one, background))
    return best


@lru_cache(4096)
def fit(color: str, *grounds: str, ratio: float = 4.5) -> str:
    """The nearest colour that is readable on all of these. If they are too different for that, the first ones count."""
    while len(grounds) > 1:
        for candidate in _lighter_and_darker(color, is_dark(grounds[0])):
            if all(contrast(candidate, ground) >= ratio for ground in grounds):
                return candidate
        grounds = grounds[:-1]
    return ensure_contrast(color, *grounds, ratio)
