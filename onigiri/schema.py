"""What a theme can say.

Every setting is a Field. The core ones (colours, terminal, wallpaper, fonts...) live here; targets add their
own through Target.fields. The CLI (`onigiri set`), the GUI editors, the validation and docs/THEMES.md are all
generated from these, so a setting is described exactly once.

Two kinds of default:
  * `default=` a value, or a function of the resolved theme. Used for colours, so a theme with three colours works.
  * no default at all (None): the setting is left alone. A palette never changes your font or gaps by accident.

Text that ends up in other programs' config files is limited to harmless characters on purpose. A theme from the
internet must not be able to smuggle a line such as `shell curl ...` into kitty.conf through a font name.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from onigiri import color as c
from onigiri.errors import ThemeError

# Letters of any script, digits, spaces and a few harmless marks. No quotes, backslashes, newlines, #, $, ;, {}, <>.
_NAME = re.compile(r"[\w][\w .,+\-()&@:/]{0,119}\Z")
# Control characters, line ends, signs that show the text behind them backwards, and halves of characters
_UNSEEN = r"\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff"
# One line of display text. Still no control characters, quotes, backslashes, braces or $.
_LINE = re.compile(rf"""[^{_UNSEEN}"'`\\{{}}$<>]{{0,200}}\Z""")
_CONTROL = re.compile(f"[{_UNSEEN}]")

KINDS = ("color", "int", "float", "bool", "enum", "name", "line", "path", "list", "map")

Resolver = Callable[[str], Any]


@dataclass(frozen=True)
class Field:
    key: str  # "section.name"
    kind: str
    label: str
    help: str = ""
    default: Any = None  # a value, a function of the resolver, or None for "leave alone"
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] = ()
    unit: str = ""
    advanced: bool = False  # the GUI folds these away

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown field kind {self.kind} for {self.key}")
        if self.key.count(".") != 1:
            raise ValueError(f"field keys look like 'section.name', not {self.key!r}")

    @property
    def section(self) -> str:
        return self.key.split(".")[0]

    @property
    def name(self) -> str:
        return self.key.split(".")[1]

    @property
    def optional(self) -> bool:
        return self.default is None

    def check(self, value: Any) -> Any:
        """The cleaned value, or ThemeError in words a person can act on."""

        def bad(expected: str, wrong: Any = value) -> ThemeError:
            try:
                shown = repr(wrong)
            except (ValueError, RecursionError):  # a number of 5000 digits, a table in a table in a table
                shown = "this"
            return ThemeError(f"{self.key}: {shown if len(shown) <= 80 else shown[:79] + '…'} is not {expected}")

        if self.kind == "color":
            try:
                return c.normalize(value)
            except ValueError:
                raise bad("a colour like #e46767") from None
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise bad("true or false")
            return value
        if self.kind in ("int", "float"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < 1e15:
                raise bad("a number")
            if self.kind == "int":
                if value != int(value):
                    raise bad("a whole number")
                value = int(value)
            else:
                value = float(value)
            if (self.min is not None and value < self.min) or (self.max is not None and value > self.max):
                raise bad(f"between {self.min:g} and {self.max:g}")
            return value
        if self.kind == "list":
            if not isinstance(value, list) or len(value) > 64:
                raise bad("a list of at most 64 entries")
            for item in value:
                if not isinstance(item, str) or not _LINE.match(item):
                    raise bad("plain text without quotes or special characters (’ works as an apostrophe)", item)
                if self.choices and item not in self.choices:
                    raise bad("one of " + ", ".join(self.choices), item)
            return list(value)
        if self.kind == "map":
            if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
                raise bad("a table of text")
            return dict(value)
        if not isinstance(value, str):
            raise bad("text")
        if self.kind == "enum":
            if value not in self.choices:
                raise bad("one of " + ", ".join(self.choices))
        elif self.kind == "name":
            if not _NAME.match(value):
                raise bad("a plain name (letters, digits, spaces and . , + - ( ) & @ : /)")
        elif self.kind == "line":
            if not _LINE.match(value):
                raise bad("one line of plain text without quotes, backslashes, braces, $ or < >")
        elif self.kind == "path":
            if not value or _CONTROL.search(value) or any(ch in value for ch in "\"'`\\$\n") or len(value) > 1024:
                raise bad("a usable file path (no quotes, backslashes or $)")
            if re.match("~[^/]", value):  # the home folder of somebody else
                raise bad("a usable file path (write ~/ or start it with /)")
        return value

    def parse(self, text: str) -> Any:
        """From the command line, where everything is text."""
        text = text.strip()
        if self.kind == "bool":
            lowered = text.lower()
            if lowered in ("true", "yes", "on", "1"):
                return True
            if lowered in ("false", "no", "off", "0"):
                return False
            raise ThemeError(f"{self.key}: {text!r} is not true or false")
        if self.kind in ("int", "float"):
            try:
                return self.check(float(text))
            except (ValueError, OverflowError):
                raise ThemeError(f"{self.key}: {text!r} is not a number") from None
        if self.kind == "list":
            return self.check([part.strip() for part in text.split(",") if part.strip()])
        if self.kind == "map":
            raise ThemeError(f"{self.key} is a table; use `onigiri edit` or the dedicated command")
        return self.check(text)


SECTIONS: dict[str, str] = {
    "colors": "Colours",
    "wallpaper": "Wallpaper",
    "terminal": "Terminal",
    "fonts": "Fonts",
    "cursor": "Mouse cursor",
    "icons": "Icons",
    "niri": "Windows (niri)",
    "keys": "Hotkeys",
    "launcher": "App launcher",
    "bar": "Bar and shell",
    "notifications": "Notifications",
    "prompt": "Shell prompt",
    "fetch": "fetch",
    "fastfetch": "fastfetch",
    "apps": "Terminal apps",
    "claude": "Claude Code",
    "boot": "Boot menu and splash",
}

def _lift(amount: float) -> Callable[[Resolver], str]:
    """A step away from the background towards the text."""
    return lambda r: c.mix(r("colors.background"), r("colors.text"), amount)


def _surface(amount: float) -> Callable[[Resolver], str]:
    """A step towards the text. If the text is too pale to be read there, a step away from it, unless the background is so
    light or dark already that nobody would see that one. The text is then made stronger, see Theme.readable."""

    def derive(r: Resolver) -> str:
        background, text = r("colors.background"), r("colors.text")
        beyond = "#ffffff" if c.luminance(background) > c.luminance(text) else "#000000"
        pale = c.contrast(text, _lift(0.12)(r)) < 4.5
        room = c.contrast(background, c.mix(background, beyond, 0.24)) > 1.1
        return c.mix(background, beyond, 2 * amount) if pale and room else c.mix(background, text, amount)

    return derive


def _quiet(amount: float) -> Callable[[Resolver], str]:
    """Text a step away from the normal one towards the background."""
    return lambda r: c.ensure_contrast(_lift(amount)(r), r("colors.background"))


def _status(hue: float, chroma: float = 0.11, ground: str = "colors.background") -> Callable[[Resolver], str]:
    """A status colour at the theme's own saturation level, readable on its background."""

    def derive(r: Resolver) -> str:
        accent_chroma = c.oklch(r("colors.accent"))[1]
        level = max(0.055, min(chroma, 0.045 + accent_chroma * 0.75))
        return c.ensure_contrast(c.from_oklch(0.74 if c.is_dark(r(ground)) else 0.5, level, hue), r(ground))

    return derive


def _on_accent(r: Resolver) -> str:
    """The theme's own dark or light, if it can be read on the accent."""
    accent = r("colors.accent")
    return c.text_on(accent, c.readable_on(accent, r("colors.background"), r("colors.text")))


def _in_terminal(key: str, ratio: float = 4.5) -> Callable[[Resolver], str]:
    """A colour of the theme, made to fit if the terminal has a background of its own."""

    def derive(r: Resolver) -> str:
        ground = r("terminal.background")
        return r(key) if ground == r("colors.background") else c.ensure_contrast(r(key), ground, ratio)

    return derive


def _black(r: Resolver) -> str:
    ground = r("terminal.background")
    return r("colors.overlay") if ground == r("colors.background") else c.mix(ground, r("terminal.foreground"), 0.12)


def _bright(key: str) -> Callable[[Resolver], str]:
    def derive(r: Resolver) -> str:
        ground = r("terminal.background")
        return c.ensure_contrast(c.adjust(r(key), lightness=0.08 if c.is_dark(ground) else -0.08), ground)

    return derive


def _cursor(r: Resolver) -> str:
    return c.ensure_contrast(r("colors.accent"), r("terminal.background"), 3)


def _selected(r: Resolver) -> str:
    return c.text_on(r("terminal.selection_bg"), r("terminal.background"), r("terminal.foreground"))


def _in_cursor(r: Resolver) -> str:
    cursor = r("terminal.cursor")
    return r("colors.accent_text") if cursor == r("colors.accent") else c.text_on(cursor, r("terminal.background"))


def _color(name: str, label: str, help: str, default: Any = None) -> Field:
    return Field(f"colors.{name}", "color", label, help, default)


CORE_FIELDS: tuple[Field, ...] = (
    # The first three are required in every theme; see theme.REQUIRED.
    _color("background", "Background", "The darkest (or lightest) surface: terminal, windows, boot menu."),
    _color("text", "Text", "Normal text on the background."),
    _color("accent", "Accent", "The one colour that stands out: focus, selection, links, the prompt."),
    _color("surface", "Surface", "Panels and cards, one step above the background.", _surface(0.06)),
    _color("overlay", "Overlay", "Menus, popups and inactive tabs, two steps up.", _surface(0.12)),
    _color("border", "Border", "Quiet lines and unfocused window borders.", _lift(0.24)),
    _color("muted", "Muted text", "Comments, hints, disabled things.", _quiet(0.5)),
    _color("subtext", "Secondary text", "Between muted and normal text.", _quiet(0.76)),
    _color("accent_text", "Text on accent", "Text that sits on top of the accent colour.", _on_accent),
    _color("secondary", "Second accent", "Used next to the accent, for example for links and paths.",
           lambda r: c.ensure_contrast(c.adjust(r("colors.accent"), hue=150, chroma=0.7), r("colors.background"))),
    _color("success", "Success", "Additions, OK, healthy.", _status(150)),
    _color("warning", "Warning", "Needs attention.", _status(85)),
    _color("error", "Error", "Failures, deletions, urgent windows.", _status(22, 0.16)),
    _color("info", "Info", "Neutral information.", _status(250)),
    # wallpaper
    Field("wallpaper.path", "path", "Wallpaper", "Image file. Relative paths start at the theme's own folder."),
    Field("wallpaper.fit", "enum", "Fit", "How the image fills the screen.",
          choices=("crop", "fit", "stretch", "center", "tile")),
    # terminal
    Field("terminal.background", "color", "Background", default=lambda r: r("colors.background")),
    Field("terminal.foreground", "color", "Text", default=_in_terminal("colors.text", 7)),
    Field("terminal.cursor", "color", "Cursor", default=_cursor),
    Field("terminal.cursor_text", "color", "Text under the cursor", default=_in_cursor, advanced=True),
    Field("terminal.selection_bg", "color", "Selection", default=lambda r: r("terminal.foreground")),
    Field("terminal.selection_fg", "color", "Selected text", default=_selected),
    Field("terminal.color0", "color", "Black", default=_black),
    Field("terminal.color1", "color", "Red", default=_in_terminal("colors.error")),
    Field("terminal.color2", "color", "Green", default=_in_terminal("colors.success")),
    Field("terminal.color3", "color", "Yellow", default=_in_terminal("colors.warning")),
    Field("terminal.color4", "color", "Blue", default=_in_terminal("colors.info")),
    Field("terminal.color5", "color", "Magenta", default=_status(320, ground="terminal.background")),
    Field("terminal.color6", "color", "Cyan", default=_status(200, ground="terminal.background")),
    Field("terminal.color7", "color", "White", default=_in_terminal("colors.subtext")),
    Field("terminal.color8", "color", "Bright black", default=_in_terminal("colors.muted")),
    Field("terminal.color9", "color", "Bright red", default=_bright("terminal.color1")),
    Field("terminal.color10", "color", "Bright green", default=_bright("terminal.color2")),
    Field("terminal.color11", "color", "Bright yellow", default=_bright("terminal.color3")),
    Field("terminal.color12", "color", "Bright blue", default=_bright("terminal.color4")),
    Field("terminal.color13", "color", "Bright magenta", default=_bright("terminal.color5")),
    Field("terminal.color14", "color", "Bright cyan", default=_bright("terminal.color6")),
    Field("terminal.color15", "color", "Bright white", default=lambda r: r("terminal.foreground")),
    Field("terminal.opacity", "float", "Opacity", "1 is solid.", min=0.1, max=1),
    Field("terminal.padding", "int", "Padding", "Space around the text.", min=0, max=80, unit="px"),
    Field("terminal.font", "name", "Font", "A monospace font family."),
    Field("terminal.font_size", "float", "Font size", min=5, max=48, unit="pt"),
    Field("terminal.cursor_shape", "enum", "Cursor shape", choices=("block", "beam", "underline")),
    Field("terminal.cursor_blink", "bool", "Blinking cursor"),
    # fonts, cursor, icons
    Field("fonts.ui", "name", "Interface font"),
    Field("fonts.ui_size", "float", "Interface font size", min=6, max=32, unit="pt"),
    Field("fonts.mono", "name", "Monospace font", "For apps that ask the desktop for one."),
    Field("fonts.mono_size", "float", "Monospace font size", min=6, max=32, unit="pt"),
    Field("cursor.theme", "name", "Cursor theme"),
    Field("cursor.size", "int", "Cursor size", min=12, max=128, unit="px"),
    Field("icons.theme", "name", "Icon theme"),
    # hotkeys: checked in depth by onigiri.keys
    Field("keys.binds", "map", "Hotkeys", "Key combination = niri action. Your own overrides from `onigiri keys` win."),
)


@lru_cache(maxsize=1)
def fields() -> dict[str, Field]:
    """Every known setting, in the order in which people see them."""
    from onigiri import targets
    from onigiri.boot.fields import BOOT_FIELDS

    found: dict[str, Field] = {f.key: f for f in CORE_FIELDS}
    for owner, more in (*((f"target {t.id}", t.fields) for t in targets.all_targets()), ("boot", BOOT_FIELDS)):
        for f in more:
            if f.key in found:
                raise ValueError(f"{f.key} is defined twice (again in {owner})")
            found[f.key] = f
    order = list(SECTIONS)
    return dict(sorted(found.items(), key=lambda item: order.index(item[1].section)))


def field(key: str) -> Field:
    known = fields()
    if key in known:
        return known[key]
    if "." not in key:  # `onigiri set accent=#f00` is what people type
        matches = [f for f in known.values() if f.name == key]
        for match in matches:
            if match.section == "colors":
                return match
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ThemeError(f"{key!r} could mean {' or '.join(m.key for m in matches)}")
    import difflib

    close = difflib.get_close_matches(key, known, 3, 0.55)
    raise ThemeError(f"there is no setting called {key!r}",
                     f"Did you mean {', '.join(close)}?" if close else "See `onigiri settings` for all of them.")


def by_section(only: Iterable[str] | None = None) -> dict[str, list[Field]]:
    grouped: dict[str, list[Field]] = {}
    for f in fields().values():
        if only is None or f.section in only:
            grouped.setdefault(f.section, []).append(f)
    return grouped
