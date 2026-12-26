"""The palette: three colours that everything follows, the ones that follow them, and the 16 of the terminal."""

from __future__ import annotations

from collections.abc import Iterable

from gi.repository import GLib, Gtk

from onigiri import color as c
from onigiri import schema
from onigiri.gui import desk, dialogs
from onigiri.gui.colorpick import ColorButton
from onigiri.gui.pages.base import Page
from onigiri.gui.rows import SettingRow, palette
from onigiri.theme import REQUIRED

WORDS = {"good": "reads well", "weak": "weak", "unreadable": "hard to read"}
SIXTEEN = [f"terminal.color{i}" for i in range(16)]
LOOKS = {"good": "dim-label", "weak": "warning", "unreadable": "error"}


class PAGE(Page):
    title = "Colours"
    intro = "Choose the first three. The others can follow them, or have a colour of their own."

    def groups(self) -> Iterable[Gtk.Widget]:
        fields = [spec for spec in schema.fields().values() if spec.section == "colors"]
        self._reads: dict[str, Gtk.Label] = {}
        main = self.settings([spec for spec in fields if spec.key in REQUIRED], "Main colours")
        rest = self._rest = self.settings([spec for spec in fields if spec.key not in REQUIRED], "Colours that follow")
        self._following = [spec.key for spec in schema.fields().values()
                           if spec.kind == "color" and spec.section in ("colors", "terminal") and spec.key not in REQUIRED]
        self._follow = dialogs.button("Let all follow", "", "Work out these and the terminal's from the main colours",
                                      lambda: self.editor.set_many(dict.fromkeys(self._following)), "flat")
        rest.set_header_suffix(self._follow)
        for row in self.rows:
            self._add_reading(row)
        return main, rest, self._terminal()

    def _add_reading(self, row: SettingRow) -> None:
        """How well the colour can be read, in words, at the end of the row's explanation."""
        if row.field.key not in desk.READ_ON:
            return
        made = dialogs.label("", "setting-help", wrap=False)
        self._reads[row.field.key] = made
        row.words.append(made)

    def _terminal(self) -> Gtk.Widget:
        self._grid: list[ColorButton] = []
        self._weak = dialogs.label("", "caption", "warning")
        grid = Gtk.Grid(column_spacing=6, row_spacing=6, column_homogeneous=True)
        for i in range(16):
            spec = schema.field(f"terminal.color{i}")
            pick = ColorButton(spec.label, lambda color, key=spec.key: self._set(key, color), with_hex=False, width=24, height=30)
            pick.palette = lambda: palette(self.editor.theme)
            pick.against = lambda: (self.editor.get("terminal.background"), 3)
            pick.add_css_class("swatch")
            pick.set_hexpand(True)
            pick.set_valign(Gtk.Align.FILL)
            self._grid.append(pick)
            grid.attach(pick, i % 8, i // 8, 1, 1)
        self._automatic = dialogs.button("Let all follow", "", "Work out these 16 from the main colours",
                                         lambda: self.editor.set_many(dict.fromkeys(SIXTEEN)), "flat")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(grid)
        box.append(self._weak)
        made = dialogs.group("Terminal colours", "The 16 colours that programs in the terminal use. Below are the bright ones.")
        made.set_header_suffix(self._automatic)
        made.add(box)
        return made

    def _set(self, key: str, color: str) -> None:
        self.editor.set(key, color)

    def refresh(self) -> None:
        super().refresh()
        theme = self.editor.theme
        for key, made in self._reads.items():
            how = desk.readable(key, theme)
            on = "on the accent" if key == "colors.accent_text" else "on the background"
            made.set_label(f"{WORDS[how][:1].upper()}{WORDS[how][1:]} {on}")
            made.set_css_classes(["setting-help", LOOKS[how]])
            made.set_visible(how != "good" or key in ("colors.text", "colors.accent"))
        lost = ", ".join(self.editor.gave_up)
        self._rest.set_description("“Automatic” means worked out from the main colours." + GLib.markup_escape_text(
            f" These are automatic again, because they could not be read any more: {lost}." if lost else ""))
        weak = []
        for i, pick in enumerate(self._grid):
            key = f"terminal.color{i}"
            pick.set_color(theme.get(key), "" if self.editor.is_set(key) else ", automatic")
            if key in desk.READ_ON and desk.readable(key, theme) == "unreadable":
                weak.append(pick.name.lower())
        self._weak.set_visible(bool(weak))
        self._weak.set_label(f"Hard to read on the terminal's background: {', '.join(weak)}.")
        self._automatic.set_visible(any(map(self.editor.is_set, SIXTEEN)))
        self._follow.set_visible(any(map(self.editor.is_set, self._following)))


def swatches(theme: object, size: int = 16) -> Gtk.Widget:
    """A row of the theme's most telling colours."""
    from onigiri.gui.colorpick import Swatch

    box = Gtk.Box(spacing=4)
    for key in ("background", "surface", "text", "accent", "secondary", "success", "warning", "error", "info"):
        box.append(Swatch(c.normalize(theme.get(f"colors.{key}")), size, size, 5))
    return box
