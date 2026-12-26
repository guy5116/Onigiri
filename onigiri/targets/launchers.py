"""App launchers: fuzzel, rofi, wofi and tofi. (Noctalia's own launcher is in noctalia.py and reads the same settings.)

A theme always brings the colours. Size, place and layout stay as they are unless the theme says something about them.
"""

from __future__ import annotations

import re
from pathlib import Path

from onigiri import color as c
from onigiri.ctx import Ctx
from onigiri.schema import Field
from onigiri.stage import Stage
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.targets.terminals import check_ini, font_pattern, ini_value, stay_below
from onigiri.theme import Theme

LAUNCHER_FIELDS = (
    Field("launcher.font", "name", "Font"),
    Field("launcher.width", "int", "Width", min=200, max=2000, unit="px"),
    Field("launcher.radius", "int", "Round corners", min=0, max=60, unit="px"),
    Field("launcher.border_width", "int", "Border width", min=0, max=12, unit="px"),
    Field("launcher.opacity", "float", "Opacity", "1 is solid.", min=0.1, max=1),
    Field("launcher.icons", "bool", "Show app icons"),
    Field("launcher.position", "enum", "Place on the screen", choices=("center", "top", "bottom", "left", "right")),
    Field("launcher.lines", "int", "Lines", "How many results are shown.", min=3, max=40),
    Field("launcher.layout", "enum", "Layout", "Launchers that only know lists stay lists.", choices=("list", "grid")),
)


class _Launcher(Target):
    section = "launcher"
    summary = "Colours; font, size, place and layout if the theme sets them."

    def folder(self, ctx: Ctx) -> Path:
        return ctx.config / self.id

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has(self.id) else f"{self.name} is not installed"

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx)])


def _backdrop(theme: Theme) -> str:
    """#rrggbbaa"""
    return c.with_alpha(theme["colors.background"], theme["launcher.opacity"] or 1)


def _inner(radius: int) -> int:
    """Corners inside a rounded box look right if they are a little less round."""
    return max(0, radius - 4)


def _rows(theme: Theme, columns: int) -> int | None:
    """launcher.lines counts results; a grid needs fewer rows for them."""
    lines = theme["launcher.lines"]
    return -(-lines // columns) if lines else None


# ---- fuzzel
class Fuzzel(_Launcher):
    id = "fuzzel"
    name = "fuzzel"
    fields = LAUNCHER_FIELDS

    def render(self, theme: Theme, stage: Stage) -> None:
        main, own = self.folder(stage.ctx) / "fuzzel.ini", self.folder(stage.ctx) / "onigiri.ini"
        yours = (stage.read(main) or "").partition("# >>> onigiri fuzzel")[0]
        stage.write(own, self.config(theme, yours))
        stay_below(stage, main, self.id, r"^include=.*/themes/noctalia$")
        stage.set_block(main, self.id, f"[main]\ninclude={stage.ctx.tilde(own)}", comment="#")

    def config(self, theme: Theme, yours: str) -> str:
        t = theme.get
        font = ini_value(yours, "font") or "monospace"
        main, border = [], []
        if t("launcher.font"):
            font = font_pattern(font, "", t("launcher.font"), None)
            main.append(f"font={font}")
        if t("icons.theme"):
            main.append(f"icon-theme={t('icons.theme')}")
        if t("launcher.icons") is not None:
            main.append(f"icons-enabled={'yes' if t('launcher.icons') else 'no'}")
        if t("launcher.position"):
            main.append(f"anchor={t('launcher.position')}")
        if t("launcher.lines"):
            main.append(f"lines={t('launcher.lines')}")
        if t("launcher.width"):
            main.append(f"width={self._characters(t('launcher.width'), font, yours)}")
        if t("launcher.border_width") is not None:
            border.append(f"width={t('launcher.border_width')}")
        if t("launcher.radius") is not None:
            border += [f"radius={t('launcher.radius')}", f"selection-radius={_inner(t('launcher.radius'))}"]
        solid = lambda key: c.bare(t(key)) + "ff"  # noqa: E731
        text = lambda key: c.bare(theme.readable(key, t("colors.background"))) + "ff"  # noqa: E731
        accent, muted = text("colors.accent"), text("colors.muted")
        colours = [f"background={_backdrop(theme)[1:]}", f"text={solid('colors.text')}", f"message={text('colors.subtext')}",
                   f"prompt={accent}", f"placeholder={muted}", f"input={solid('colors.text')}", f"match={accent}",
                   f"selection={solid('colors.accent')}", f"selection-text={solid('colors.accent_text')}",
                   f"selection-match={solid('colors.accent_text')}", f"counter={muted}", f"border={solid('colors.accent')}"]
        parts = [("main", main), ("border", border), ("colors", colours)]
        return f"# {HEADER}\n" + "".join(f"\n[{name}]\n" + "\n".join(lines) + "\n" for name, lines in parts if lines)

    @staticmethod
    def _characters(pixels: int, font: str, yours: str) -> int:
        """fuzzel counts its width in characters, without the padding. A character is about 0.6 times as wide as the font
        is high, and a point is 4/3 pixels."""
        size = re.search(r":size=(\d+(?:\.\d+)?)", font.split(",")[0])
        padding = ini_value(yours, "horizontal-pad") or ""
        content = pixels - 2 * (int(padding) if padding.isdecimal() else 40)
        return max(10, round(content / ((float(size[1]) if size else 12) * 0.8 or 1)))

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        folder = self.folder(stage.ctx)
        return check_ini(self, stage, "fuzzel", folder / "onigiri.ini", folder / "fuzzel.ini")

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "fuzzel.ini", self.id)
        stage.delete(self.folder(stage.ctx) / "onigiri.ini")


# ---- rofi
class Rofi(_Launcher):
    """The import comes after your own theme and only replaces what it names, so the layout of that theme stays. Setting
    launcher.layout gives rofi a complete new look."""

    id = "rofi"
    name = "rofi"
    PLACES = {"center": "center", "top": "north", "bottom": "south", "left": "west", "right": "east"}

    def render(self, theme: Theme, stage: Stage) -> None:
        main = self.folder(stage.ctx) / "config.rasi"
        stay_below(stage, main, self.id, r"^\s*@theme")  # from rofi-theme-selector; it would drop everything before it
        stage.write(self.folder(stage.ctx) / "onigiri.rasi", self.style(theme, stage.read(main) or ""))
        stage.set_block(main, self.id, '@import "onigiri"', comment="//")

    def style(self, theme: Theme, yours: str) -> str:
        t = theme.get
        text, accent, error, line = (t(f"colors.{key}") for key in ("text", "accent", "error", "border"))
        field = t("colors.surface") if t("launcher.layout") else t("colors.background")  # what the input stands on
        muted, urgent = (theme.readable(f"colors.{key}", t("colors.background")) for key in ("muted", "error"))
        everything = [("text-color", text), ("border-color", line), ("separatorcolor", line), ("background-color", "transparent")]
        settings, window = [], []
        if t("launcher.font"):
            size = re.findall(r'(?<![\w-])font:\s*"[^"\n]*?(\d+(?:\.\d+)?)"', yours)
            everything.insert(0, ("font", f'"{t("launcher.font")} {size[-1] if size else 12}"'))
        if t("launcher.icons") is not None:
            settings.append(("show-icons", "true" if t("launcher.icons") else "false"))
        if t("icons.theme"):
            settings.append(("icon-theme", f'"{t("icons.theme")}"'))
        if t("launcher.width"):
            window.append(("width", f"{t('launcher.width')}px"))
        if t("launcher.position"):
            window += [("location", self.PLACES[t("launcher.position")]), ("anchor", self.PLACES[t("launcher.position")])]
        if t("launcher.border_width") is not None:
            window.append(("border", f"{t('launcher.border_width')}px"))
        if t("launcher.radius") is not None:
            window.append(("border-radius", f"{t('launcher.radius')}px"))
        plain = [("background-color", "transparent")]
        rules = [
            ("configuration", settings), ("*", everything),
            ("window", [*window, ("background-color", _backdrop(theme)), ("border-color", accent)]),
            ("mainbox, inputbar, message, listview, mode-switcher, sidebar", plain),
            ("prompt, textbox-prompt-colon", [*plain, ("text-color", theme.readable("colors.accent", field))]),
            ("entry", [*plain, ("text-color", theme.readable("colors.text", field)),
                       ("placeholder-color", theme.readable("colors.muted", field))]),
            ("num-rows, num-filtered-rows, textbox-num-sep, case-indicator", [*plain, ("text-color", muted)]),
            ("textbox", [*plain, ("text-color", text)]),
            ("error-message", [("background-color", _backdrop(theme)), ("text-color", urgent)]),
            ("scrollbar", [("background-color", "transparent"), ("handle-color", line)]),
            ("element normal.normal, element alternate.normal, button", [*plain, ("text-color", text)]),
            ("element normal.active, element alternate.active",
             [*plain, ("text-color", theme.readable("colors.accent", t("colors.background")))]),
            ("element normal.urgent, element alternate.urgent", [*plain, ("text-color", urgent)]),
            ("element selected.normal, element selected.active, button selected",
             [("background-color", accent), ("text-color", theme.ink(accent))]),
            ("element selected.urgent", [("background-color", error), ("text-color", theme.ink(error))]),
            ("element-text, element-icon", [*plain, ("text-color", "inherit")]),
            *self._shape(theme),
        ]
        blocks = [f"{name} {{\n" + "".join(f"    {key}: {value};\n" for key, value in lines) + "}\n"
                  for name, lines in rules if lines]
        return f"// {HEADER}\n\n" + "\n".join(blocks)

    @staticmethod
    def _shape(theme: Theme) -> list[tuple[str, list[tuple[str, str]]]]:
        t = theme.get
        layout, radius = t("launcher.layout"), t("launcher.radius")
        rows = _rows(theme, 4 if layout == "grid" else 1)
        listview = [("lines", str(rows))] if rows else []
        element = [("border-radius", f"{_inner(radius)}px")] if radius is not None else []
        if not layout:
            return [("listview", listview), ("element", element)]
        grid = layout == "grid"
        return [
            ("window", [("padding", "0")]),
            ("mainbox", [("padding", "14px"), ("spacing", "12px")]),
            ("inputbar", [*element, ("padding", "10px 12px"), ("spacing", "8px"), ("background-color", t("colors.surface"))]),
            ("message", [("padding", "4px 12px"), ("border", "0")]),
            ("listview", [*listview, ("columns", "4" if grid else "1"), ("flow", "horizontal"), ("spacing", "4px"),
                          ("padding", "0"), ("border", "0"), ("scrollbar", "false")]),
            ("element", [*element, ("padding", "12px" if grid else "8px 10px"), ("spacing", "8px" if grid else "10px"),
                         ("orientation", "vertical" if grid else "horizontal")]),
            ("element-icon", [("size", "3em" if grid else "1.4em"), ("horizontal-align", "0.5")]),
            ("element-text", [("horizontal-align", "0.5" if grid else "0"), ("vertical-align", "0.5")]),
        ]

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "config.rasi", self.id)
        stage.delete(self.folder(stage.ctx) / "onigiri.rasi")


# ---- wofi
class Wofi(_Launcher):
    """wofi's config has no includes, and it hands its stylesheet to GTK as text without a place, so @import would need
    absolute paths. Both files get a marked block instead."""

    id = "wofi"
    name = "wofi"

    def stylesheet(self, config: str, ctx: Ctx) -> Path | None:
        """The stylesheet in use, or None if it is somewhere else than in wofi's own folder."""
        folder = self.folder(ctx)
        values = dict(re.findall(r"^(style|stylesheet) *= *([^#\n]*?) *(?:#.*)?$", config, re.M))
        value = values.get("style") or values.get("stylesheet") or "style.css"
        path = folder / value  # an absolute one replaces the folder
        inside = path.is_relative_to(folder) and ".." not in path.parts and ("style" not in values or value.startswith("/"))
        return path if inside else None

    def render(self, theme: Theme, stage: Stage) -> None:
        config = self.folder(stage.ctx) / "config"
        stage.set_block(config, self.id, self.config(theme), comment="#")
        style = self.stylesheet(stage.read(config) or "", stage.ctx)
        if style:
            stage.set_block(style, self.id, self.style(theme), comment="/*")
        else:
            stage.notes.append(f"wofi keeps its colours: {stage.ctx.tilde(config)} names a stylesheet elsewhere. "
                               "Remove that line to use the theme.")

    @staticmethod
    def config(theme: Theme) -> str:
        t = theme.get
        lines = [f"gtk_dark={'true' if theme.dark else 'false'}"]
        if t("launcher.width"):
            lines.append(f"width={t('launcher.width')}")
        columns = 2 if t("launcher.layout") == "grid" else 1
        if t("launcher.lines"):
            lines.append(f"lines={_rows(theme, columns)}")
        if t("launcher.position"):
            lines.append(f"location={t('launcher.position')}")
        if t("launcher.icons") is not None:
            lines.append(f"allow_images={'true' if t('launcher.icons') else 'false'}")
        if t("launcher.layout"):
            lines.append(f"columns={columns}")
        return "\n".join(lines)

    @staticmethod
    def style(theme: Theme) -> str:
        t = theme.get
        radius, border, surface = t("launcher.radius"), t("launcher.border_width"), t("colors.surface")
        rgba = "rgba({}, {}, {}, {:g})".format(*c.rgb(t("colors.background")), t("launcher.opacity") or 1)
        window = [f"background-color: {rgba}", f"color: {t('colors.text')}", f"border-color: {t('colors.accent')}"]
        inner = []
        if border is not None:
            window += ["border-style: solid", f"border-width: {border}px"]
        if radius is not None:
            window.append(f"border-radius: {radius}px")
            inner.append(f"border-radius: {_inner(radius)}px")
        rules = [
            ("*", [f'font-family: "{t("launcher.font")}"'] if t("launcher.font") else []),
            ("#window", window),
            ("#outer-box, #scroll, #inner-box, #expander-box", ["background-color: transparent"]),
            ("#input", [f"background-color: {surface}", "background-image: none",
                        f"color: {theme.readable('colors.text', surface)}",
                        f"caret-color: {theme.readable('colors.accent', surface, ratio=3)}",
                        f"border-color: {t('colors.border')}", "box-shadow: none", *inner]),
            ("#input:focus", [f"border-color: {t('colors.accent')}"]),
            ("#entry", inner),
            ("#text", [f"color: {t('colors.text')}"]),
            ("#entry:selected", [f"background-color: {t('colors.accent')}", "background-image: none", "outline: none"]),
            ("#entry:selected #text, #text:selected", [f"color: {t('colors.accent_text')}"]),
        ]
        if t("launcher.layout"):
            rules += [("#outer-box", ["margin: 0", "padding: 12px"]), ("#input", ["margin: 0 0 10px", "padding: 4px 10px"]),
                      ("#entry", ["padding: 6px 8px"]), ("#img", ["margin-right: 10px"])]
        blocks = [f"{name} {{\n" + "".join(f"  {line};\n" for line in lines) + "}" for name, lines in rules if lines]
        return "\n".join(blocks)

    def eject(self, stage: Stage) -> None:
        config = self.folder(stage.ctx) / "config"
        style = self.stylesheet(stage.read(config) or "", stage.ctx)
        for path in {config, self.folder(stage.ctx) / "style.css", style or config}:
            stage.remove_block(path, self.id)


# ---- tofi
class Tofi(_Launcher):
    id = "tofi"
    name = "tofi"

    def render(self, theme: Theme, stage: Stage) -> None:
        stage.write(self.folder(stage.ctx) / "onigiri", self.config(theme))
        stage.set_block(self.folder(stage.ctx) / "config", self.id, "include = onigiri", comment="#")

    @staticmethod
    def config(theme: Theme) -> str:
        t = theme.get
        text, none = t("colors.text"), "#00000000"
        accent, muted = (theme.readable(f"colors.{key}", t("colors.background")) for key in ("accent", "muted"))
        lines = [("background-color", _backdrop(theme)), ("border-color", t("colors.accent")),
                 ("outline-color", t("colors.border")), ("text-color", text), ("prompt-color", accent),
                 ("placeholder-color", muted), ("input-color", text), ("text-cursor-color", accent),
                 ("text-cursor-background", t("colors.background")), ("default-result-color", text),
                 ("alternate-result-color", text), ("selection-color", accent), ("selection-match-color", none),
                 *((f"{part}-background", none) for part in ("prompt", "placeholder", "input", "default-result",
                                                             "alternate-result", "selection"))]
        shape = []
        if t("launcher.font"):
            shape.append(("font", f'"{t("launcher.font")}"'))
        for key, option in (("width", "width"), ("radius", "corner-radius"), ("border_width", "border-width"),
                            ("position", "anchor"), ("lines", "num-results")):
            if t(f"launcher.{key}") is not None:
                shape.append((option, t(f"launcher.{key}")))
        if t("launcher.border_width") is not None:
            shape.append(("outline-width", 0))  # two more lines around the border, 4 pixels each unless told otherwise
        return f"# {HEADER}\n\n" + "\n".join(f"{key} = {value}" for key, value in lines) + "\n" + "".join(
            f"\n{key} = {value}" for key, value in shape) + ("\n" if shape else "")

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "config", self.id)
        stage.delete(self.folder(stage.ctx) / "onigiri")


TARGETS: tuple[Target, ...] = (Fuzzel(), Rofi(), Wofi(), Tofi())
