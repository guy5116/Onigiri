"""Choosing a colour: hex, and lightness, colour and hue in OKLCH, where a step looks equally large everywhere."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from gi.repository import Graphene, Gtk

from onigiri import color as c
from onigiri.gui.dialogs import label, spoken
from onigiri.gui.scene import Box, rect, rgba, rounded, stop

MAX_CHROMA = 0.32
STOPS = 13


class Swatch(Gtk.Widget):
    """A filled rounded square."""

    __gtype_name__ = "OnigiriSwatch"

    def __init__(self, color: str = "#000000", width: int = 28, height: int = 28, radius: float = 7):
        super().__init__(width_request=width, height_request=height, valign=Gtk.Align.CENTER,
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.radius = radius
        self.color = color

    def set_color(self, color: str) -> None:
        if color != self.color:
            self.color = color
            self.queue_draw()

    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        box = Box(0, 0, self.get_width(), self.get_height())
        shape = rounded(box, self.radius)
        snap.push_rounded_clip(shape)
        snap.append_color(rgba(self.color), rect(box))
        snap.pop()
        line = self.get_color()  # a quiet line, so that a white swatch does not vanish on white
        line.alpha = 0.22
        snap.append_border(shape, [1] * 4, [line] * 4)


class _Track(Gtk.Widget):
    """The colours a slider runs through, drawn behind it."""

    __gtype_name__ = "OnigiriTrack"

    def __init__(self) -> None:
        super().__init__(height_request=14, valign=Gtk.Align.CENTER, can_target=False,
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.colors: list[str] = []

    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        box = Box(0, 0, self.get_width(), self.get_height())
        if not self.colors or box.w < 2:
            return
        snap.push_rounded_clip(rounded(box, box.h / 2))
        last = len(self.colors) - 1
        snap.append_linear_gradient(rect(box), Graphene.Point().init(0, 0), Graphene.Point().init(box.w, 0),
                                    [stop(i / last, color) for i, color in enumerate(self.colors)])
        snap.pop()


def verdict(ratio: float, good: float) -> tuple[str, str]:
    """(words, css class) for a contrast ratio."""
    if ratio >= good:
        return "Good to read", "success"
    return ("Weak, but readable", "warning") if ratio >= good * 2 / 3 else ("Hard to read", "error")


class ColorEditor(Gtk.Box):
    """The content of the popover. Calls changed(colour) on every move."""

    __gtype_name__ = "OnigiriColorEditor"

    def __init__(self, color: str, changed: Callable[[str], None], palette: Mapping[str, str],
                 against: tuple[str, float] | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10, width_request=264)
        self._changed = changed
        self._against = against  # (colour it stands on, contrast that is good)
        self._quiet = False
        self.color = color
        self._lch = list(c.oklch(color))
        top = Gtk.Box(spacing=8)
        self._swatch = Swatch(color, 40, 34)
        self.entry = Gtk.Entry(hexpand=True, max_length=9, width_chars=9, text=color)
        self.entry.add_css_class("monospace")
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["Colour as #rrggbb"])
        self.entry.connect("changed", self._typed)
        self.entry.connect("activate", self._typed, True)
        top.append(self._swatch)
        top.append(self.entry)
        self.append(top)
        self.scales: list[Gtk.Scale] = []
        self._tracks: list[_Track] = []
        for name, high, step in (("Lightness", 1, 0.01), ("Colourfulness", MAX_CHROMA, 0.005), ("Hue", 360, 1)):
            self.append(self._channel(name, high, step))
        self._reads = label("", "caption")
        self._reads.set_visible(against is not None)
        self.append(self._reads)
        self.append(self._palette(palette))
        self._show()

    def _channel(self, name: str, high: float, step: float) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        box.append(label(name, "caption", "dim-label"))
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, draw_value=False, hexpand=True,
                          adjustment=Gtk.Adjustment(lower=0, upper=high, step_increment=step, page_increment=step * 10))
        scale.add_css_class("channel")
        scale.update_property([Gtk.AccessibleProperty.LABEL], [name])
        scale.connect("value-changed", self._slid, len(self.scales))
        track = _Track()
        over = Gtk.Overlay(child=track)
        over.add_overlay(scale)
        over.set_measure_overlay(scale, True)
        self.scales.append(scale)
        self._tracks.append(track)
        box.append(over)
        return box

    def _palette(self, palette: Mapping[str, str]) -> Gtk.Widget:
        """The theme's own colours, one click away."""
        box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=9, min_children_per_line=9,
                          column_spacing=3,
                          row_spacing=3, homogeneous=True)
        seen: dict[str, str] = {}
        for name, color in palette.items():
            seen.setdefault(color, name)
        for color, name in list(seen.items())[:18]:
            pick = Gtk.Button(child=Swatch(color, 20, 20, 5), tooltip_text=f"{name}, {color}")
            pick.add_css_class("flat")
            pick.add_css_class("swatch")
            pick.update_property([Gtk.AccessibleProperty.LABEL], [f"Use {name}, {color}"])
            pick.connect("clicked", lambda _, color=color: self.pick(color))
            box.append(pick)
        return box

    # ---- in and out
    def close(self) -> None:
        """Take what was typed last, and let go of everything: its handlers would keep it in memory, see dialogs.let_go."""
        self._typed(self.entry, True)
        while child := self.get_first_child():
            self.remove(child)
        vars(self).clear()

    def pick(self, color: str) -> None:
        self._take(color)
        self._changed(self.color)

    def _take(self, color: str) -> None:
        self.color = c.normalize(color)
        lightness, chroma, hue = c.oklch(self.color)
        self._lch = [lightness, chroma, hue if chroma > 0.002 else self._lch[2]]  # grey has no hue; keep the one we had
        self._show()

    def _typed(self, entry: Gtk.Entry, done: bool = False) -> None:
        if self._quiet:
            return
        text = entry.get_text().strip()
        try:
            color = c.normalize(text)
        except ValueError:
            entry.add_css_class("error")
            return
        entry.remove_css_class("error")
        if color == self.color or not done and len(text.lstrip("#")) == 3:  # #abc may still become #abcdef
            return
        self._take(color)
        self._changed(self.color)

    def _slid(self, scale: Gtk.Scale, index: int) -> None:
        if self._quiet:
            return
        self._lch[index] = scale.get_value()
        self.color = c.from_oklch(*self._lch)
        self._show(moved=index)
        self._changed(self.color)

    def _show(self, moved: int | None = None) -> None:
        self._quiet = True
        self._swatch.set_color(self.color)
        if self.entry.get_text().strip().lower() != self.color:
            self.entry.set_text(self.color)
        self.entry.remove_css_class("error")
        for i, scale in enumerate(self.scales):
            if i != moved:
                scale.set_value(self._lch[i])
        lightness, chroma, hue = self._lch
        steps = [i / (STOPS - 1) for i in range(STOPS)]
        for track, colors in zip(self._tracks, ([c.from_oklch(s, chroma, hue) for s in steps],
                                                [c.from_oklch(lightness, s * MAX_CHROMA, hue) for s in steps],
                                                [c.from_oklch(lightness, max(chroma, 0.05), s * 360) for s in steps])):
            track.colors = colors
            track.queue_draw()
        if self._against:
            on, good = self._against
            ratio = c.contrast(self.color, on)
            words, look = verdict(ratio, good)
            self._reads.set_label(f"{words} (contrast {ratio:.1f})")
            self._reads.set_css_classes(["caption", look])
        self._quiet = False


class ColorButton(Gtk.MenuButton):
    """Shows a colour, opens the editor. The popover is only made when it is needed."""

    __gtype_name__ = "OnigiriColorButton"

    def __init__(self, name: str, picked: Callable[[str], None], *, with_hex: bool = True, width: int = 30, height: int = 26):
        super().__init__(valign=Gtk.Align.CENTER)
        self.name = name
        self._picked = picked
        self.color = "#000000"
        self.palette: Callable[[], Mapping[str, str]] = dict
        self.against: Callable[[], tuple[str, float] | None] = lambda: None
        self.editor: ColorEditor | None = None
        self._swatch = Swatch(width=width, height=height)
        box = Gtk.Box(spacing=8)
        box.append(self._swatch)
        self._hex = label("", "monospace", "caption", wrap=False) if with_hex else None
        if self._hex:
            box.append(self._hex)
        self.set_child(box)
        self.add_css_class("color")
        self.set_create_popup_func(self._create)

    def set_color(self, color: str, note: str = "") -> None:
        self.color = color
        self._swatch.set_color(color)
        if self._hex:
            self._hex.set_label(color)
        self.set_tooltip_text(f"{self.name}: {color}{note}")
        spoken(self, f"{self.name}, {color}{note}. Change it")
        if self.editor and self.editor.color != color and self.get_active():
            self.editor._take(color)

    def _create(self, *_: object) -> None:
        if not self.get_popover():
            self.set_popover(Gtk.Popover())
            self.get_popover().connect("closed", self._closed)
            self.get_popover().connect_after("map", self._opened)
        self.editor = ColorEditor(self.color, self._picked, self.palette(), self.against())
        self.get_popover().set_child(self.editor)

    def _opened(self, _: Gtk.Popover) -> None:
        """By itself a popover does this only the first time, and later what is typed would go nowhere."""
        if self.editor:
            self.editor.entry.grab_focus()

    def _closed(self, popover: Gtk.Popover) -> None:
        editor, self.editor = self.editor, None
        if editor:
            popover.set_child(None)
            editor.close()
