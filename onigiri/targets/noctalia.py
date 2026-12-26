"""The Noctalia shell: bar, panels, launcher, notifications, lock screen, session menu, and the wallpaper.

Colours go into a palette file of our own, ~/.config/noctalia/palettes/Onigiri.json, which is then selected. Everything
else goes through Noctalia's command interface (desktop.Noctalia); its settings.toml is never edited behind its back.
"""

from __future__ import annotations

import json
import tempfile
import tomllib
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from onigiri import color as c
from onigiri import fsio
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError, ThemeError
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets import wallpaper
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.theme import REQUIRED, Theme

PALETTE = "Onigiri"
SCHEME = f"custom {PALETTE}"
DEFAULT_SCHEME = "builtin Noctalia"
ANSI = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")

# Theme setting -> Noctalia setting. "bar." settings belong to a named bar: shape goes for every bar, place for the first.
BAR_LOOK = {
    "bar.opacity": "background_opacity",
    "bar.radius": "radius",
    "bar.border_width": "border_width",
    "bar.shadow": "shadow",
    "bar.capsules": "capsule",
    "bar.font_scale": "font_scale",
}
BAR_PLACE = {
    "bar.position": "position",
    "bar.thickness": "thickness",
    "bar.margin": "margin_edge",
    "bar.inset": "margin_ends",
}
SHELL = {
    "bar.roundness": "shell.corner_radius_scale",
    "bar.panels": "shell.panel.transparency_mode",
    "bar.panel_border": "shell.panel.border_width",
    "bar.panel_shadow": "shell.panel.shadow",
    "launcher.icons": "shell.launcher.show_icons",
}
LAUNCHER_PLACE = {"center": "center", "top": "top_center", "bottom": "bottom_center", "left": "center_left",
                  "right": "center_right"}
LAUNCHER_WIDTH = (560, 1100)  # what Noctalia allows
MAX_TOAST_BORDER = 6
FILL = {"crop": "crop", "fit": "fit", "stretch": "stretch", "center": "center", "tile": "repeat"}


# ---- Noctalia's own templates for other apps
def templates_on(ctx: Ctx) -> set[str]:
    """The apps that Noctalia colours itself. After every change of its palette it picks its own theme for them again, so
    a theme of ours would not last."""
    settings: dict[str, Any] = {}
    for path in (*sorted((ctx.config / "noctalia").glob("*.toml")), ctx.state / "noctalia/settings.toml"):  # the last one counts
        try:
            settings |= tomllib.loads((fsio.read_bytes(path) or b"").decode())["theme"]["templates"]
        except (OnigiriError, ValueError, KeyError, TypeError):
            continue
    on: set[str] = set()
    for kind in ("builtin", "community"):
        ids = settings.get(f"{kind}_ids")
        if isinstance(ids, list) and settings.get(f"enable_{kind}_templates", True):
            on |= set(filter(None, map(str, ids)))
    return on


def does_itself(ctx: Ctx, template: str, name: str) -> str | None:
    """Why the app `name` is better left to Noctalia, which uses the same colours."""
    if template not in templates_on(ctx) or not ctx.has("noctalia"):
        return None
    return f"Noctalia colours {name} itself; to leave that to Onigiri, turn it off among its templates"


# ---- colours
def counterpart(theme: Theme) -> Theme:
    """The same theme by day, or by night: background and text trade places, the accent keeps its hue."""
    _, chroma, hue = c.oklch(theme["colors.background"])
    paper, ink = (0.97, 0.26) if theme.dark else (0.17, 0.92)
    background = c.from_oklch(paper, min(chroma, 0.012), hue)
    values = {"colors.background": background, "colors.text": c.from_oklch(ink, min(chroma, 0.012), hue),
              "colors.accent": c.ensure_contrast(theme["colors.accent"], background, 4.5)}
    assert set(values) == set(REQUIRED)
    return replace(theme, values=values, _cache={})


def variant(theme: Theme) -> dict[str, Any]:
    """One mode of a palette. Format 1 of the file, because every Noctalia since version 4 reads it."""
    background, surface = theme["colors.background"], theme["colors.surface"]
    hover = c.mix(theme["colors.overlay"], theme["colors.accent"], 0.3)
    # These fill buttons, but Noctalia also writes with them, on panels and on cards
    primary, secondary, tertiary, error, text, subtext = (
        theme.readable(f"colors.{role}", background, surface)
        for role in ("accent", "secondary", "info", "error", "text", "subtext"))
    roles = {
        "mPrimary": primary, "mOnPrimary": theme.ink(primary), "mSecondary": secondary, "mOnSecondary": theme.ink(secondary),
        "mTertiary": tertiary, "mOnTertiary": theme.ink(tertiary), "mError": error, "mOnError": theme.ink(error),
        "mSurface": background, "mOnSurface": text,
        "mSurfaceVariant": surface, "mOnSurfaceVariant": subtext,
        "mOutline": theme["colors.border"], "mShadow": "#000000",
        "mHover": hover, "mOnHover": theme.ink(hover),
    }
    ansi = theme.ansi
    return {**roles, "terminal": {
        "background": theme["terminal.background"], "foreground": theme["terminal.foreground"],
        "cursor": theme["terminal.cursor"], "cursorText": theme["terminal.cursor_text"],
        "selectionBg": theme["terminal.selection_bg"], "selectionFg": theme["terminal.selection_fg"],
        "normal": dict(zip(ANSI, ansi[:8])), "bright": dict(zip(ANSI, ansi[8:]))}}


# ---- values as Noctalia writes them: TOML
def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f"'{value}'"  # Field values have no quotes
    return repr(round(value, 4)) if isinstance(value, float) else str(value)


def _meaning(text: str | None) -> Any:
    try:
        return tomllib.loads(f"value = {text}")["value"] if text else None
    except tomllib.TOMLDecodeError:
        return None


def _same(now: Any, wanted: Any) -> bool:
    if isinstance(now, (int, float)) and isinstance(wanted, (int, float)) and bool not in (type(now), type(wanted)):
        return abs(now - wanted) < 1e-5
    return type(now) is type(wanted) and now == wanted


class Noctalia(Target):
    id = "noctalia"
    name = "Noctalia"
    section = "bar"
    summary = "Colours of the bar, panels, launcher, notifications and lock screen, the bar's shape, and the wallpaper."
    fields = (
        Field("bar.position", "enum", "Position", "Which edge of the screen the bar sits on.",
              choices=("top", "bottom", "left", "right")),
        Field("bar.thickness", "int", "Thickness", min=16, max=120, unit="px"),
        Field("bar.opacity", "float", "Opacity", "1 is solid, 0 shows only the icons and text.", min=0, max=1),
        Field("bar.radius", "int", "Round corners", min=0, max=60, unit="px"),
        Field("bar.margin", "int", "Distance from the edge", "Above 0 the bar floats.", min=0, max=100, unit="px"),
        Field("bar.inset", "int", "Space at both ends", "0 makes the bar as long as the screen.", min=0, max=1500, unit="px"),
        Field("bar.border_width", "float", "Border", "In the theme's border colour. 0 for none.", min=0, max=6, unit="px"),
        Field("bar.shadow", "bool", "Shadow"),
        Field("bar.capsules", "bool", "Pills", "Puts every item of the bar on a small rounded background."),
        Field("bar.font_scale", "float", "Text size", "1 is normal.", min=0.5, max=2),
        Field("bar.roundness", "float", "Roundness of the shell",
              "For panels, buttons and cards. 0 is square, 1 normal, 2 very round.", min=0, max=2),
        Field("bar.panels", "enum", "See-through panels", "How much of the desktop shines through menus and panels.",
              choices=("solid", "soft", "glass")),
        Field("bar.panel_border", "float", "Panel border", "Floating panels only.", min=0, max=6, unit="px", advanced=True),
        Field("bar.panel_shadow", "bool", "Panel shadow", advanced=True),
    )

    def __init__(self) -> None:
        self._known_bars: dict[Path, list[str]] = {}

    def _palette(self, ctx: Ctx) -> Path:
        return ctx.config / "noctalia" / "palettes" / f"{PALETTE}.json"

    def _read_bars(self, ctx: Ctx) -> list[str]:
        """Bars have names of their own choice. Setting something for a name that does not exist would create a second bar."""
        provider = ctx.providers["noctalia"]
        names = _meaning(provider.get(["config:bar.order"])["config:bar.order"])
        names = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
        if names:  # else Noctalia may not have answered
            self._known_bars[ctx.config] = names
        return names or ["default"]

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("noctalia"):
            return "Noctalia is not installed"
        return None if ctx.providers["noctalia"].available() else "Noctalia is not running"

    def missed(self, ctx: Ctx) -> str:
        if not ctx.has("noctalia") or not (ctx.state / "noctalia/settings.toml").exists():  # installed, but never used
            return ""
        return ("Noctalia is not running, so its bar, launcher, notifications and wallpaper keep their look. When it runs again: "
                "onigiri apply")

    # ---- the wanted result
    def _set(self, stage: Stage, path: str, value: Any) -> None:
        """Noctalia prints 0.88 as 0.8799999952316284, so what counts is the meaning, not the text."""
        key = f"config:{path}"
        now, wanted = stage.get_setting("noctalia", key), _literal(value)
        stage.set_setting("noctalia", key, now if _same(_meaning(now), _meaning(wanted)) else wanted)

    def render(self, theme: Theme, stage: Stage) -> None:
        self._colors(theme, stage)
        self._wallpaper(theme, stage)
        self._bar(theme, stage)
        self._launcher(theme, stage)
        for key, path in SHELL.items():
            value = _optional(theme, key)
            if value is not None:
                self._set(stage, path, value)
        toast_border = _optional(theme, "notifications.border_width")
        if toast_border is not None:
            self._set(stage, "notification.border_width", float(min(MAX_TOAST_BORDER, toast_border)))
        # Noctalia follows the desktop's font (targets/gtk.py) unless it was given one of its own
        if theme["fonts.ui"] and _meaning(stage.get_setting("noctalia", "config:shell.font_family")):
            self._set(stage, "shell.font_family", theme["fonts.ui"])

    def _colors(self, theme: Theme, stage: Stage) -> None:
        file = self._palette(stage.ctx)
        before = {key: value for key in ("scheme", "mode") if (value := stage.get_setting("noctalia", key))}
        if before.get("scheme", SCHEME) == SCHEME:
            before = self._before(stage)
        dark, light = (theme, counterpart(theme)) if theme.dark else (counterpart(theme), theme)
        palette = {"note": HEADER, "before": before, "dark": variant(dark), "light": variant(light)}
        stage.write(file, json.dumps(palette, indent=2, ensure_ascii=False) + "\n")
        stage.set_setting("noctalia", "scheme", SCHEME)
        stage.set_setting("noctalia", "mode", theme.mode)

    def _before(self, stage: Stage) -> dict[str, str]:
        """The colours that were chosen before the first theme, noted in our palette file. Noctalia ignores the note."""
        try:
            before = json.loads(stage.read(self._palette(stage.ctx)) or "{}")["before"]
            return {k: v for k, v in before.items() if k in ("scheme", "mode") and isinstance(v, str)}
        except (ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _wallpaper(self, theme: Theme, stage: Stage) -> None:
        path, _ = wallpaper.chosen(theme)
        if path and str(path) != " ".join(str(path).split()):  # it takes commands apart at spaces and joins them with one
            stage.notes.append(f"Noctalia cannot open {path.name}: it stumbles over two spaces in a row. Rename the file.")
        elif path:
            stage.set_setting("noctalia", "wallpaper", str(path))
        if theme["wallpaper.fit"]:
            self._set(stage, "wallpaper.fill_mode", FILL[theme["wallpaper.fit"]])

    def _bar(self, theme: Theme, stage: Stage) -> None:
        look = {name: theme[key] for key, name in BAR_LOOK.items() if theme[key] is not None}
        place = {name: theme[key] for key, name in BAR_PLACE.items() if theme[key] is not None}
        if not look and not place:
            return
        valid = stage.ctx.providers["noctalia"].valid_key
        for index, bar in enumerate(self._read_bars(stage.ctx)):
            if not valid(f"config:bar.{bar}.position"):
                stage.notes.append(f"The bar {bar!r} is left alone, because of its unusual name")
                continue
            for name, value in {**look, **(place if index == 0 else {})}.items():
                self._set(stage, f"bar.{bar}.{name}", value)

    def _launcher(self, theme: Theme, stage: Stage) -> None:
        width, layout, position = (_optional(theme, f"launcher.{name}") for name in ("width", "layout", "position"))
        if width is not None:
            self._set(stage, "shell.launcher.width", max(LAUNCHER_WIDTH[0], min(LAUNCHER_WIDTH[1], width)))
        if layout is not None:
            self._set(stage, "shell.launcher.app_grid", layout == "grid")
        if position in LAUNCHER_PLACE:
            self._set(stage, "shell.panel.launcher_placement", "floating")  # attached ones stay at their bar
            self._set(stage, "shell.panel.launcher_position", LAUNCHER_PLACE[position])

    # ---- checks
    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        found = wallpaper.problems(self.id, theme)
        with tempfile.TemporaryDirectory(prefix="onigiri-") as folder:
            palette, config = Path(folder, "palette.json"), Path(folder, "settings.toml")
            palette.write_bytes(stage.read_bytes(self._palette(stage.ctx)) or b"")
            result = stage.ctx.runner.run(["noctalia", "theme", "--theme-json", str(palette), "--both"], effect=False)
            if result.code == 1:
                found.append(Problem(self.id, f"Noctalia does not accept the colours: {_first_line(result.err)}",
                                     "Your Noctalia may be too old for this theme; version 5 works."))
            # Noctalia refuses settings it does not know. Better to hear that now than half way through.
            settings = {k.removeprefix("config:"): v for (provider, k), v in stage._settings.items()
                        if provider == "noctalia" and k.startswith("config:")}
            if settings:
                config.write_text("".join(f"{key} = {value}\n" for key, value in settings.items()), encoding="utf-8")
                result = stage.ctx.runner.run(["noctalia", "config", "validate", str(config)], effect=False)
                complaints = [line.split(": ", 1)[-1] for line in (result.out + "\n" + result.err).splitlines()
                              if line.startswith(("WARN", "ERROR"))]
                found += [Problem(self.id, f"Noctalia does not know this setting: {text}",
                                  "Update Noctalia, or remove the setting from the theme.") for text in complaints[:3]]
        return found

    # ---- afterwards
    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        changed = {s.key for s in settings}
        palette = any(f.path == self._palette(ctx) for f in files)
        if palette and "scheme" not in changed:
            # Noctalia watches its settings, not the palette files, so the same name with new colours goes unnoticed
            result = ctx.runner.run(["noctalia", "msg", "config-reload"], timeout=8)
            if not result.ok:
                return ["Noctalia could not be refreshed; its new colours show after the next login"]
        if not palette and not changed & {"scheme", "mode", "wallpaper"}:
            return []
        messages = []
        ejected = any(f.path == self._palette(ctx) and f.after is None for f in files)
        if not ejected and not ctx.sandbox:
            showing = ctx.runner.run(["noctalia", "msg", "color-scheme-get"], effect=False, timeout=8).out.strip()
            if showing and showing != SCHEME:
                messages.append("The wallpaper is one of your Noctalia favourites and brings its own colours, which win. "
                                "Take its star away in Noctalia's wallpaper panel to see the theme's.")
        if ctx.has("noctalia-greeter") and not self._greeter_follows(ctx):
            messages.append("To give the login screen the same look: noctalia msg greeter-sync (it may ask for your password)")
        return messages

    def _greeter_follows(self, ctx: Ctx) -> bool:
        key = "config:shell.greeter_sync.auto_sync"
        return ctx.providers["noctalia"].get([key])[key] == "true"

    def eject(self, stage: Stage) -> None:
        file = self._palette(stage.ctx)
        if not stage.exists(file):
            return
        before = self._before(stage)
        stage.delete(file)
        if stage.get_setting("noctalia", "scheme") == SCHEME:
            stage.set_setting("noctalia", "scheme", before.get("scheme", DEFAULT_SCHEME))
            if "mode" in before:
                stage.set_setting("noctalia", "mode", before["mode"])

    def sources(self, ctx: Ctx) -> Sources:
        bars = self._known_bars.get(ctx.config) or self._read_bars(ctx)
        valid = ctx.providers["noctalia"].valid_key
        keys = ["wallpaper", "scheme", "mode", "config:wallpaper.fill_mode", "config:shell.font_family",
                "config:shell.launcher.width", "config:shell.launcher.app_grid", "config:shell.panel.launcher_placement",
                "config:shell.panel.launcher_position", "config:notification.border_width"]
        keys += [f"config:{path}" for path in SHELL.values()]
        keys += [f"config:bar.{bar}.{name}" for bar in bars for name in (*BAR_LOOK.values(), *BAR_PLACE.values())]
        return Sources([self._palette(ctx)], [("noctalia", key) for key in keys if valid(key)])


def _optional(theme: Theme, key: str) -> Any:
    """For settings that another target defines."""
    try:
        return theme[key]
    except ThemeError:
        return None


def _first_line(text: str) -> str:
    return (text.strip().splitlines() or ["no reason given"])[0].removeprefix("error: ")[:200]


TARGETS: tuple[Target, ...] = (Noctalia(),)
