"""How the desktop looks where a theme says nothing: your own gaps, borders and cursor, so that the preview is of your desktop
and "Change" starts from what you have. Only reads, and has a guess for everything it cannot find out."""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from onigiri import color as c
from onigiri import fsio, schema
from onigiri.ctx import Ctx
from onigiri.desktop import alike
from onigiri.engine import Engine
from onigiri.errors import OnigiriError
from onigiri.keys import NiriConfig
from onigiri.targets.gtk import INTERFACE, plain
from onigiri.targets.terminals import Kitty
from onigiri.theme import READ_ON as THEME_READ_ON
from onigiri.theme import Theme

# niri's own defaults, and ordinary values for the rest
USUAL: dict[str, Any] = {
    "niri.border": False, "niri.border_width": 4, "niri.ring": True, "niri.ring_width": 4, "niri.border_angle": 45,
    "niri.gaps": 16, "niri.corner_radius": 0, "niri.inactive_opacity": 1.0, "niri.shadow": False, "niri.shadow_softness": 30,
    "niri.shadow_spread": 5, "niri.shadow_offset": 5, "niri.shadow_color": "#000000", "niri.border_active2": "",
    "niri.blur": False, "niri.blur_passes": 3, "niri.blur_noise": 0.02, "niri.blur_saturation": 1.5,
    "niri.animations": True, "niri.animation_speed": 1.0,
    "terminal.opacity": 1.0, "terminal.padding": 8, "terminal.font": "", "terminal.font_size": 11.0,
    "terminal.cursor_shape": "block", "terminal.cursor_blink": True, "terminal.min_contrast": 1.0,
    "fonts.ui": "", "fonts.ui_size": 11.0, "fonts.mono": "", "fonts.mono_size": 11.0,
    "cursor.theme": "", "cursor.size": 24, "icons.theme": "",
    "bar.position": "top", "bar.thickness": 34, "bar.opacity": 1.0, "bar.radius": 0, "bar.margin": 0, "bar.inset": 0,
    "bar.border_width": 0.0, "bar.shadow": False, "bar.capsules": False, "bar.font_scale": 1.0, "bar.roundness": 1.0,
    "bar.panel_border": 1.0,
    "launcher.width": 600, "launcher.radius": 12, "launcher.border_width": 1, "launcher.opacity": 1.0, "launcher.icons": True,
    "launcher.position": "center", "launcher.lines": 8, "launcher.layout": "list",
    "notifications.radius": 10, "notifications.border_width": 1,
    "prompt.style": "lean", "prompt.character": "❯", "prompt.lines": 1, "prompt.time": "off",
    "fetch.speed": 1.0, "fetch.size": 1.0, "fastfetch.logo_width": 30, "fastfetch.separator": " ",
    "wallpaper.fit": "crop", "boot.text_scale": 1,
}


def _line(section: Any, name: str, found: dict[str, Any], key: str) -> None:
    node = section.child(name)
    if not node:
        return
    if node.child("on") or node.child("off"):  # naming only its settings does not turn a line on
        found[f"niri.{key}"] = not node.child("off")
    width = node.child("width")
    if width and isinstance(width.value, (int, float)):
        found[f"niri.{key}_width"] = round(width.value)


def _niri(ctx: Ctx) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for _, node in NiriConfig(ctx).nodes:
        if node.name == "layout":
            gaps = node.child("gaps")
            if gaps and isinstance(gaps.value, (int, float)):
                found["niri.gaps"] = round(gaps.value)
            _line(node, "border", found, "border")
            _line(node, "focus-ring", found, "ring")
            shadow = node.child("shadow")
            if shadow:
                found["niri.shadow"] = bool(shadow.child("on")) and not shadow.child("off")
        elif node.name == "window-rule" and not any(child.name in ("match", "exclude") for child in node.children):
            radius = node.child("geometry-corner-radius")
            if radius and isinstance(radius.value, (int, float)):
                found["niri.corner_radius"] = round(radius.value)
        elif node.name == "cursor":
            theme, size = node.child("xcursor-theme"), node.child("xcursor-size")
            if theme and isinstance(theme.value, str):
                found["cursor.theme"] = theme.value
            if size and isinstance(size.value, int):
                found["cursor.size"] = size.value
    return found


def _yours(ctx: Ctx, provider: str, keys: Iterable[str]) -> dict[str, str | None]:
    """Settings as they would be without a theme. The font of the theme in use is not yours, the one from before it is."""
    if not ctx.providers[provider].available():
        return {}
    found, originals = ctx.providers[provider].get(keys), Engine(ctx).state()["originals"]
    for key, value in found.items():
        known = originals.get(f"{provider} {key}")
        if known and any(alike(value, ours) for ours in known["ours"]):
            found[key] = known["before"]
    return found


def _interface(ctx: Ctx) -> dict[str, Any]:
    names = {"cursor-theme": "cursor.theme", "icon-theme": "icons.theme", "font-name": "fonts.ui",
             "monospace-font-name": "fonts.mono"}
    found: dict[str, Any] = {}
    for full, value in _yours(ctx, "gsettings", [f"{INTERFACE} {name}" for name in names]).items():
        text = plain(value)
        if not text:
            continue
        key = names[full.split(" ")[1]]
        family, _, size = text.rpartition(" ")
        if key.startswith("fonts.") and family and size.replace(".", "", 1).isdigit():
            found[key], found[f"{key}_size"] = family, float(size)
        else:
            found[key] = text
    return found


def _wallpaper(ctx: Ctx) -> dict[str, Any]:
    value = _yours(ctx, "noctalia", ["wallpaper"]).get("wallpaper")
    if not value:
        return {}
    paths = list(json.loads(value).values()) if value.startswith("{") else [value]
    return next(({"wallpaper.path": p} for p in paths if isinstance(p, str) and p.startswith("/") and Path(p).is_file()), {})


# kitty's name -> ours, and what its value means there
KITTY: dict[str, tuple[str, Callable[[str], Any]]] = {
    "font_family": ("terminal.font", lambda text: None if text in ("monospace", "auto") else text),
    "font_size": ("terminal.font_size", float), "background_opacity": ("terminal.opacity", float),
    "window_padding_width": ("terminal.padding", lambda text: round(float(text.split()[0]) * 96 / 72)),
    "cursor_shape": ("terminal.cursor_shape", str.lower),
    "cursor_blink_interval": ("terminal.cursor_blink", lambda text: float(text.split()[0]) != 0),
    "cursor_trail": ("terminal.cursor_trail", lambda text: float(text) != 0), "tab_bar_style": ("terminal.tab_style", str)}


def _kitty(ctx: Ctx) -> dict[str, Any]:
    """What kitty.conf says itself. What it includes is mostly themes. As in kitty, the last line of a name counts."""
    text = (fsio.read_bytes(Kitty().folder(ctx) / "kitty.conf") or b"").decode("utf-8", "replace")
    found: dict[str, Any] = {}
    for name, value in re.findall(r"^[ \t]*(\w+)[ \t]+(.*\S)", text, re.M):
        if name in KITTY:
            key, read = KITTY[name]
            with contextlib.suppress(OnigiriError, ValueError):  # a way of writing it that a theme does not know
                found[key] = schema.field(key).check(read(value))
    return found


def look_around(ctx: Ctx) -> dict[str, Any]:
    """Setting -> how you have it yourself, as far as that can be found out. Starts programs, so not on the main loop."""
    found: dict[str, Any] = {}
    for part in (_interface, _niri, _kitty, _wallpaper):
        with contextlib.suppress(OnigiriError, ValueError, TypeError, AttributeError, OSError):
            found |= part(ctx)
    return found


def readable(role: str, theme: Theme) -> str:
    """How well a colour of the theme can be read where it is used: good, weak, unreadable, or "" if it is not for text."""
    if role not in READ_ON:
        return ""
    on, good = READ_ON[role]
    ratio = c.contrast(theme.get(role), theme.get(on))
    return "good" if ratio >= good else "weak" if ratio >= good * 2 / 3 else "unreadable"


# text role -> what it stands on, and the contrast from which it reads well. The accent is no text, but has to stand out
READ_ON: dict[str, tuple[str, float]] = {"colors.accent": ("colors.background", 3)}
for _text, _ground, _least in THEME_READ_ON:
    READ_ON.setdefault(_text, (_ground, _least))
