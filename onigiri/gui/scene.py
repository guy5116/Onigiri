"""A small desktop, painted from a theme: wallpaper, bar, windows, launcher, a notification, the cursor.

Look works out every colour and measure once per edit. arrange() says where things go and knows nothing of GTK. Painter turns
both into render nodes, which the graphics card draws; its text layouts are kept, because making them is the slow part.

Sizes in a theme are for a real screen. Here everything is smaller by one factor, the zoom, so that proportions stay true.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from typing import Any, NamedTuple

from gi.repository import Gdk, Graphene, Gsk, Gtk, Pango

from onigiri import color as c
from onigiri.gui.desk import USUAL
from onigiri.targets import shell
from onigiri.theme import Theme

RICE = Gsk.Path.parse("M64 13c9 0 15 5 20 13l31 56c8 15 0 31-17 31H30c-17 0-25-16-17-31l31-56c5-8 11-13 20-13z")  # 128 x 128
POINT = 96 / 72
Run = tuple[str, str, str, bool]  # text, colour, background or "", bold


class Box(NamedTuple):
    x: float
    y: float
    w: float
    h: float

    def inset(self, by: float) -> Box:
        return Box(self.x + by, self.y + by, max(0, self.w - 2 * by), max(0, self.h - 2 * by))

    def holds(self, x: float, y: float) -> bool:
        return self.x <= x < self.x + self.w and self.y <= y < self.y + self.h


class Region(NamedTuple):
    """A part of the picture that leads to a page when it is clicked."""

    box: Box
    page: str
    label: str


class Look:
    """Everything the painter needs to know. A setting the theme leaves alone comes from your desktop, else from USUAL."""

    def __init__(self, theme: Theme, desk: Mapping[str, Any] = USUAL, change: tuple[str, Any, Any] | None = None):
        self.theme = theme
        self.desk = desk
        self.change = change  # the last edit, for the diff in the terminal: (setting, before, after)
        for role in ("background", "text", "accent", "surface", "overlay", "border", "muted", "subtext", "accent_text",
                     "secondary", "success", "warning", "error", "info"):
            setattr(self, role, theme.get(f"colors.{role}"))
        self.ansi = theme.ansi
        self.dark = theme.dark

    def __getitem__(self, key: str) -> Any:
        value = self.theme.get(key)
        return self.desk.get(key, USUAL.get(key)) if value is None else value

    @cached_property
    def shell(self) -> shell.Look:
        return shell.Look(self.theme)

    @cached_property
    def tide(self) -> dict[str, str]:
        return {k: v if v == "normal" else f"#{v}" for k, v in shell.tide_colors(self.shell, self["prompt.style"]).items()}

    @cached_property
    def lines(self) -> tuple[tuple[float, str, str], ...]:
        """Around the focused window, from the outside in: (width, colour, second colour or "")."""
        second = self["niri.border_active2"] or ""
        ring = (self["niri.ring_width"], self["niri.ring_active"], second)
        border = (self["niri.border_width"], self["niri.border_active"], second)
        return tuple(line for line, on in ((ring, self["niri.ring"]), (border, self["niri.border"])) if on and line[0])

    @property
    def border_size(self) -> float:
        """What a border takes away from every window. The focus ring takes nothing."""
        return self["niri.border_width"] if self["niri.border"] else 0


# ---- where things go
@dataclass
class Places:
    zoom: float
    bar: Box
    work: Box
    terminal: Box  # windows without their border
    files: Box
    beyond: Box | None  # the next column, half out of sight
    launcher: Box | None
    note: Box | None
    upright: bool  # the bar stands at the left or right edge


def _edge(area: Box, side: str, depth: float) -> tuple[Box, Box]:
    """Cut a strip off one side: (strip, rest)."""
    x, y, w, h = area
    if side == "bottom":
        return Box(x, y + h - depth, w, depth), Box(x, y, w, h - depth)
    if side == "left":
        return Box(x, y, depth, h), Box(x + depth, y, w - depth, h)
    if side == "right":
        return Box(x + w - depth, y, depth, h), Box(x, y, w - depth, h)
    return Box(x, y, w, depth), Box(x, y + depth, w, h - depth)


def zoom_for(width: float, height: float) -> float:
    tall = height > width * 1.15
    return max(0.3, min(0.95, 0.72 * width / 420 if tall else 0.62 * min(width / 520, height / 270)))


def arrange(look: Look, width: float, height: float, *, card: bool = False) -> Places:
    zoom = zoom_for(width, height)
    side = look["bar.position"]
    upright = side in ("left", "right")
    margin, inset = look["bar.margin"] * zoom, min(look["bar.inset"] * zoom, (height if upright else width) * 0.3)
    thickness = max(8.0, look["bar.thickness"] * zoom)
    screen = Box(0, 0, width, height)
    strip, work = _edge(screen, side, thickness + margin)
    along = margin if margin else 0
    if upright:
        bar = Box(margin if side == "left" else strip.x, along + inset, thickness, height - 2 * (along + inset))
    else:
        bar = Box(along + inset, margin if side == "top" else strip.y, width - 2 * (along + inset), thickness)

    gap = min(look["niri.gaps"] * zoom, min(work.w, work.h) * 0.12)
    line = look.border_size * zoom
    inner = work.inset(gap)
    tall = height > width * 1.15
    peek = max(0.0, min(30 * zoom, inner.w * 0.08)) if not card else 0
    column = inner.w - (gap + peek if peek else 0)
    beyond = Box(inner.x + column + gap, inner.y, width, inner.h).inset(line) if peek else None
    if tall:  # some of the wallpaper stays in sight in either case
        first, second = (inner.h - gap) * 0.5, (inner.h - gap) * 0.3
        terminal, files = Box(inner.x, inner.y, column, first), Box(inner.x, inner.y + first + gap, column, second)
    else:
        first = (column - gap) * 0.6
        terminal = Box(inner.x, inner.y, first, inner.h)
        files = Box(inner.x + first + gap, inner.y, column - first - gap, inner.h * 0.64)
    return Places(zoom, bar, work, terminal.inset(line), files.inset(line), beyond, _launcher(look, work, files, zoom, tall),
                  None if card else _note(work, zoom, gap), upright)


APPS = (("Rice cooker", "accent"), ("Writer", "info"), ("Terminal", "secondary"), ("Print", "success"), ("Drive", "warning"),
        ("Prism", "error"), ("Risotto", "info"), ("Brick", "secondary"))


def _launcher(look: Look, work: Box, files: Box, zoom: float, tall: bool) -> Box:
    share = look["launcher.width"] / 600
    width = min(work.w * 0.82, max(110 * zoom, (300 if tall else 250) * zoom * share))
    limit = work.h * (0.5 if tall else 0.78)
    most = len(APPS) if look.theme.get("launcher.lines") else 5 if tall else 4  # what somebody has set is worth the room
    rows = max(1, min(look["launcher.lines"], most, int((limit / zoom - 52) / 34)))
    height = min(limit, (52 + 34 * rows) * zoom if look["launcher.layout"] == "list" else 190 * zoom)
    position, away = look.theme.get("launcher.position"), 14 * zoom
    middle_x, middle_y = work.x + (work.w - width) / 2, work.y + (work.h - height) / 2
    if position is None:  # out of the way of the terminal
        return Box(middle_x if tall else min(files.x + files.w * 0.5 - width / 2, work.x + work.w - width - away),
                   work.y + work.h - height - away * 1.6, width, height)
    spots = {"center": (middle_x, middle_y),
             "top": (middle_x, work.y + away), "bottom": (middle_x, work.y + work.h - height - away),
             "left": (work.x + away, middle_y), "right": (work.x + work.w - width - away, middle_y)}
    return Box(*spots[position], width, height)


def _note(work: Box, zoom: float, gap: float) -> Box:
    width, height = min(work.w * 0.6, 236 * zoom), 58 * zoom
    away = gap + 10 * zoom
    return Box(work.x + work.w - width - away, work.y + away, width, height)


# ---- the terminal's text
def _prompt(look: Look, command: str, columns: int) -> list[list[Run | tuple[str, str, str]]]:
    """The lines of one prompt with a command behind it. A run of three is a separator: (shape, colour, background)."""
    tide, style, theme = look.tide, look["prompt.style"], look.theme
    clock = {"24h": "10:42", "12h": "10:42 AM"}.get(look["prompt.time"], "")
    two, sign = look["prompt.lines"] == 2, look["prompt.character"]
    typed: list[Any] = [(f"{sign} ", tide["character_color"], "", True), *command_runs(look, command)]
    icons = bool(theme.get("prompt.icons"))
    parts = [("~/onigiri", tide["pwd_color_anchors"], tide["pwd_bg_color"], True),
             ("main", tide["git_color_branch"], tide["git_bg_color"], False)]
    if icons:
        parts.insert(0, ("▲", tide["os_color"], tide["os_bg_color"], True))
    if style == "lean":
        head: list[Any] = []
        for text, color, _, bold in parts:
            head += [(f"{text} ", color, "", bold)]
        right = [(clock, tide["time_color"], "", False)] if clock else []
        if not two:
            return [_spread(look, head + typed, right, columns, False)]
        return [_spread(look, head, right, columns, True), typed]
    shape = theme.get("prompt.separators") or "sharp"
    ends = theme.get("prompt.ends") or "sharp"
    bar: list[Any] = [(ends + "<", parts[0][2], "")] if ends != "flat" and theme.get("prompt.ends") else []
    for i, (text, color, background, bold) in enumerate(parts):
        if i:
            before = parts[i - 1][2]
            bar.append((shape if before != background else shape + "|", before if before != background else look.muted,
                        background))
        bar.append((f" {text} ", color, background, bold))
    bar.append((ends + ">" if ends != "flat" else "", parts[-1][2], ""))
    right = []
    if clock:
        fill = tide["time_bg_color"]
        right = [(ends + "<" if ends != "flat" else "", fill, ""), (f" {clock} ", tide["time_color"], fill, False)]
    if not two:
        return [_spread(look, [*bar, (" ", look.text, "", False), *typed[1:]], right, columns, False)]
    if theme.get("prompt.frame"):
        frame = tide["prompt_color_frame_and_connection"]
        bar.insert(0, ("╭─", frame, "", False))
        typed.insert(0, ("╰─", frame, "", False))
    return [_spread(look, bar, right, columns, True), typed]


def _length(runs: Iterable[tuple]) -> int:
    return sum(len(run[0]) if len(run) == 4 else bool(run[0]) for run in runs)


def _spread(look: Look, left: list, right: list, columns: int, connect: bool) -> list:
    """Left part, a gap that may hold dots or a line, right part."""
    if not right:
        return left
    space = columns - _length(left) - _length(right) - 1
    if space < 1:
        return left
    sign = {"dots": "·", "line": "─"}.get(look["prompt.connection"] or "", " ") if connect else " "
    return [*left, (sign * space, look.tide["prompt_color_frame_and_connection"], "", False), *right]


def command_runs(look: Look, command: str) -> list[Run]:
    if not command:
        return []
    program, _, rest = command.partition(" ")
    return [(program, look.shell.lead, "", False), *([(f" {rest}", look.shell.text, "", False)] if rest else [])]


def _shown(value: Any) -> str:
    return "unset" if value is None else f'"{value}"' if isinstance(value, str) else str(value).lower()


def terminal_lines(look: Look, columns: int, rows: int, content: str) -> list[list[Any]]:
    """What stands in the terminal: a fetch with system information, a listing and a diff if there is room for all of it, else
    what the page is about."""
    gap: list[list[Any]] = [[]] if look.theme.get("prompt.newline") else []
    fetch = [*_prompt(look, "fastfetch", columns), *_fetch(look), *gap]
    work = [*_prompt(look, "ls", columns), *_listing(look), *gap, *_prompt(look, "git diff", columns), *_diff(look), *gap]
    if content == "claude":
        work = [*_prompt(look, "claude", columns), *_claude(look), *gap]
    colors: list[list[Any]] = [[("colours", "", "", False)], [("colours", "", "", True)]]
    last = _prompt(look, "", columns)
    if len(fetch) + len(work) + len(colors) + len(last) <= rows:
        return [*fetch, *work, *colors, *last]
    return [*(fetch if content == "fetch" else work), *colors, *gap, *last]


def _listing(look: Look) -> list[list[Run]]:
    s, theme = look.shell, look.theme
    text = theme.get("terminal.foreground")
    selected = ("theme.toml", theme.get("terminal.selection_fg"), theme.get("terminal.selection_bg"), False)
    return [[("docs/", s.lead, "", True), ("     README.md  ", text, "", False), ("wall.png", look.ansi[5], "", False)],
            [("onigiri/", s.lead, "", True), ("  ", text, "", False), selected, (" ", text, "", False),
             ("run.sh", s.green, "", False)]]


def _diff(look: Look) -> list[list[Run]]:
    """The last edit, as git would show it."""
    key, before, after = look.change or ("colors.accent", "#999999", look.accent)
    section, name = key.split(".")
    return [[(f"@@ {section} @@", look.ansi[6], "", False)], [(f"-{name} = {_shown(before)}", look.ansi[1], "", False)],
            [(f"+{name} = {_shown(after)}", look.ansi[2], "", False)]]


def _claude(look: Look) -> list[list[Run]]:
    """Claude Code at work, with the first of your spinner words."""
    theme = look.theme
    text, words = theme.get("terminal.foreground"), theme.get("claude.spinner_verbs") or ("Thinking",)
    return [[("> ", theme.get("colors.muted"), "", False), ("Make it warmer", text, "", False)],
            [("● ", look.success, "", False), ("Update", text, "", True), ("(theme.toml)", text, "", False)], *_diff(look),
            [(f"✻ {words[0]}…", look.accent, "", False)]]


LOGO_WIDTH, LOGO_ROWS = 14, 7


def _fetch(look: Look) -> list[list[Any]]:
    """The logo is drawn over the empty columns of the lines that follow the one that says "logo"."""
    theme = look.theme
    label, value = theme.get("fetch.label"), theme.get("terminal.foreground")
    separator = (theme.get("fastfetch.separator") or " ").strip()[:3]
    rows = (("", ""), ("OS", "Linux"), ("WM", "niri"), ("Shell", "fish"), ("Theme", theme.name[:18]), ("Uptime", "2 h 10 min"),
            ("Memory", "3 of 16 GB"))
    lines = [[(" " * LOGO_WIDTH, value, "", False), (f"{name + separator:<8}", label, "", True), (text, value, "", False)]
             for name, text in rows]
    if theme.get("fastfetch.logo") != "none":
        lines[0].insert(0, ("logo", "", "", False))
    return [*lines, []]


# ---- painting
@lru_cache(maxsize=4096)
def rgba(color: str, alpha: float = 1.0) -> Gdk.RGBA:
    value = Gdk.RGBA()
    value.red, value.green, value.blue = (v / 255 for v in c.rgb(color))
    value.alpha = alpha
    return value


def rect(box: Box) -> Graphene.Rect:
    return Graphene.Rect().init(*box)


def rounded(box: Box, radius: float) -> Gsk.RoundedRect:
    shape = Gsk.RoundedRect()
    shape.init_from_rect(rect(box), max(0.0, min(radius, box.w / 2, box.h / 2)))
    return shape


def stop(offset: float, color: str, alpha: float = 1.0) -> Gsk.ColorStop:
    value = Gsk.ColorStop()
    value.offset, value.color = offset, rgba(color, alpha)
    return value


@dataclass
class Pictures:
    """Loaded somewhere else, never while painting."""

    wallpaper: Gdk.Texture | None = None
    cursor: Gdk.Texture | None = None
    cursor_hot: tuple[int, int] = (0, 0)
    cursor_drawn_for: int = 24


@dataclass
class Painter:
    """Paints one Look into a snapshot. Keep it around: it remembers its text layouts."""

    context: Pango.Context
    _layouts: dict[tuple[str, str, float, bool, float], Pango.Layout] = field(default_factory=dict)
    _cells: dict[tuple[str, float], tuple[float, float]] = field(default_factory=dict)

    # ---- text
    def layout(self, text: str, family: str, size: float, bold: bool = False, width: float = 0) -> Pango.Layout:
        key = (text, family, round(size, 1), bold, round(width))
        if key not in self._layouts:
            if len(self._layouts) > 1500:
                self._layouts.clear()
            made = Pango.Layout.new(self.context)
            font = Pango.FontDescription.new()
            font.set_family(family)
            font.set_absolute_size(max(1, round(size, 1)) * Pango.SCALE)
            font.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
            made.set_font_description(font)
            made.set_text(text, -1)
            if width:
                made.set_width(round(width) * Pango.SCALE)
                made.set_ellipsize(Pango.EllipsizeMode.END)
                made.set_height(-1)
            self._layouts[key] = made
        return self._layouts[key]

    def forget(self) -> None:
        """Fonts or the screen's scale have changed."""
        self._layouts.clear()
        self._cells.clear()

    def write(self, snap: Gtk.Snapshot, layout: Pango.Layout, x: float, y: float, color: str, alpha: float = 1.0) -> None:
        snap.save()
        snap.translate(Graphene.Point().init(x, y))
        snap.append_layout(layout, rgba(color, alpha))
        snap.restore()

    def label(self, snap: Gtk.Snapshot, text: str, box: Box, family: str, size: float, color: str, *, bold: bool = False,
              align: float = 0.0, alpha: float = 1.0) -> float:
        """One line, centred from top to bottom, cut off with … if the box is too narrow. Returns its width."""
        if box.w < 4 or box.h < 2:
            return 0
        layout = self.layout(text, family, size, bold)
        width, height = layout.get_pixel_size()
        if width > box.w:
            layout = self.layout(text, family, size, bold, box.w)
            width = min(box.w, layout.get_pixel_size()[0])
        self.write(snap, layout, box.x + (box.w - width) * align, box.y + (box.h - height) / 2, color, alpha)
        return width

    # ---- shapes
    @staticmethod
    def fill(snap: Gtk.Snapshot, box: Box, color: str, radius: float = 0, alpha: float = 1.0) -> None:
        if box.w <= 0 or box.h <= 0 or alpha <= 0:
            return
        if radius <= 0.3:
            snap.append_color(rgba(color, alpha), rect(box))
            return
        snap.push_rounded_clip(rounded(box, radius))
        snap.append_color(rgba(color, alpha), rect(box))
        snap.pop()

    @staticmethod
    def frame(snap: Gtk.Snapshot, box: Box, color: str, width: float, radius: float, alpha: float = 1.0) -> None:
        """A line along the inside of the box."""
        if width > 0 and box.w > 0 and box.h > 0:
            snap.append_border(rounded(box, radius), [width] * 4, [rgba(color, alpha)] * 4)

    @staticmethod
    def ring(snap: Gtk.Snapshot, box: Box, width: float, radius: float, first: str, second: str, angle: float) -> None:
        """A line around the outside of the box, in one colour or a gradient, as niri draws borders."""
        outer = box.inset(-width)
        curve = radius + width if radius else 0
        if not second:
            Painter.frame(snap, outer, first, width, curve)
            return
        builder = Gsk.PathBuilder()
        builder.add_rounded_rect(rounded(outer, curve))
        builder.add_rounded_rect(rounded(box, radius))
        turn = math.radians(angle)
        half = (abs(outer.w * math.sin(turn)) + abs(outer.h * math.cos(turn))) / 2
        x, y = outer.x + outer.w / 2, outer.y + outer.h / 2
        dx, dy = math.sin(turn) * half, -math.cos(turn) * half
        snap.push_fill(builder.to_path(), Gsk.FillRule.EVEN_ODD)
        snap.append_linear_gradient(rect(outer), Graphene.Point().init(x - dx, y - dy), Graphene.Point().init(x + dx, y + dy),
                                    [stop(0, first), stop(1, second)])
        snap.pop()

    @staticmethod
    def shape(snap: Gtk.Snapshot, path: Gsk.Path, box: Box, color: str, alpha: float = 1.0, *, units: float = 128) -> None:
        snap.save()
        snap.translate(Graphene.Point().init(box.x, box.y))
        snap.scale(box.w / units, box.h / units)
        snap.append_fill(path, Gsk.FillRule.WINDING, rgba(color, alpha))
        snap.restore()

    # ---- the whole
    def paint(self, snap: Gtk.Snapshot, width: float, height: float, look: Look, pictures: Pictures, *, content: str = "ls",
              card: bool = False) -> list[Region]:
        """Returns what can be clicked, topmost first."""
        places = arrange(look, width, height, card=card)
        z = places.zoom
        screen = Box(0, 0, width, height)
        snap.push_clip(rect(screen))
        self.backdrop(snap, screen, look, pictures)
        quiet = look["niri.inactive_opacity"]
        for box in filter(None, (places.beyond, places.files)):
            faded = quiet < 1
            if faded:
                snap.push_opacity(quiet)
            self.window(snap, box, look, z, focused=False)
            if box is places.files:
                self.files(snap, box, look, z)
            if faded:
                snap.pop()
        self.window(snap, places.terminal, look, z, focused=True, pictures=pictures, screen=screen)
        colors = self.terminal(snap, places.terminal, look, z, content)
        self.bar(snap, places, look)
        if places.launcher and not (card and width < 150):
            self.launcher(snap, places.launcher, look, z)
        if places.note:
            self.note(snap, places.note, look, z)
        if not card:
            self.cursor(snap, places, look, pictures)
        snap.pop()
        return self._regions(places, colors, screen, content)

    @staticmethod
    def _regions(places: Places, colors: Box | None, screen: Box, content: str) -> list[Region]:
        found = [(places.note, "bar", "Notifications"), (places.launcher, "bar", "App launcher"), (places.bar, "bar", "Bar"),
                 (colors, "colors", "Colours"), (places.terminal, "prompt" if content == "fetch" else "terminal", "Terminal"),
                 (places.files, "windows", "Windows"), (places.beyond, "windows", "Windows"), (screen, "wallpaper", "Wallpaper")]
        return [Region(box, page, label) for box, page, label in found if box]

    # ---- behind everything
    def backdrop(self, snap: Gtk.Snapshot, screen: Box, look: Look, pictures: Pictures) -> None:
        snap.append_color(rgba(look.background), rect(screen))
        if pictures.wallpaper:
            self._picture(snap, screen, pictures.wallpaper, look["wallpaper.fit"])
        else:
            self._hills(snap, screen, look)

    @staticmethod
    def _picture(snap: Gtk.Snapshot, screen: Box, texture: Gdk.Texture, fit: str) -> None:
        w, h = texture.get_width(), texture.get_height()
        if fit == "stretch":
            snap.append_texture(texture, rect(screen))
            return
        if fit == "tile":
            tile = Box(0, 0, screen.w / 3, screen.w / 3 * h / w)
            snap.push_repeat(rect(screen), rect(tile))
            snap.append_texture(texture, rect(tile))
            snap.pop()
            return
        scale = {"crop": max, "fit": min}.get(fit, lambda a, b: min(a, b) * 0.7)(screen.w / w, screen.h / h)
        box = Box((screen.w - w * scale) / 2, (screen.h - h * scale) / 2, w * scale, h * scale)
        snap.append_texture(texture, rect(box))

    def _hills(self, snap: Gtk.Snapshot, screen: Box, look: Look) -> None:
        """No wallpaper in the theme: rice-ball mountains in its own colours."""
        w, h = screen.w, screen.h
        sky = c.mix(look.background, look.accent, 0.16 if look.dark else 0.12)
        snap.append_linear_gradient(rect(screen), Graphene.Point().init(0, 0), Graphene.Point().init(0, h),
                                    [stop(0, look.background), stop(0.55, sky), stop(1, look.surface)])
        size = max(w, h * 0.9)
        sun = Box(w * 0.68, h * 0.16, size * 0.2, size * 0.2)
        self.fill(snap, sun, c.mix(sky, look.accent, 0.55), sun.w / 2)
        for x, top, scale, amount in ((0.36, 0.40, 0.95, 0.10), (-0.32, 0.50, 0.92, 0.17), (0.18, 0.66, 1.0, 0.24)):
            box = Box(w * x, h * top, size * scale, size * scale)
            self.shape(snap, RICE, box, c.mix(look.background, look.secondary if amount == 0.17 else look.accent, amount))

    # ---- windows
    def window(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float, *, focused: bool, pictures: Pictures | None = None,
               screen: Box | None = None) -> None:
        radius = look["niri.corner_radius"] * z
        if look["niri.shadow"]:
            whole = box.inset(-look.border_size * z)
            snap.append_outset_shadow(rounded(whole, radius + look.border_size * z if radius else 0),
                                      rgba(look["niri.shadow_color"], 0.47), 0, look["niri.shadow_offset"] * z,
                                      look["niri.shadow_spread"] * z, look["niri.shadow_softness"] * z)
        if not focused:
            if look.border_size:
                self.ring(snap, box, look.border_size * z, radius, look["niri.border_inactive"], "", 0)
            return
        opacity = look["terminal.opacity"]
        if opacity < 1 and pictures and screen and (look["terminal.blur"] or look["niri.blur"]):
            snap.push_rounded_clip(rounded(box, radius))
            snap.push_blur(5 * look["niri.blur_passes"] * z)
            self.backdrop(snap, screen, look, pictures)
            snap.pop()
            snap.pop()
        distance = 0.0
        for width, first, second in reversed(look.lines):  # the border sits at the window, the focus ring outside of it
            self.ring(snap, box.inset(-distance), width * z, radius + distance if radius else 0, first, second,
                      look["niri.border_angle"])
            distance += width * z

    def terminal(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float, content: str) -> Box | None:
        """Returns where the block with the 16 colours is."""
        theme = look.theme
        snap.push_rounded_clip(rounded(box, look["niri.corner_radius"] * z))
        snap.append_color(rgba(theme.get("terminal.background"), look["terminal.opacity"]), rect(box))
        family = theme.get("terminal.font") or look["fonts.mono"] or "monospace"
        size = min(26.0, look["terminal.font_size"]) * POINT * z
        cell, height = self._cell(family, size)
        inside = box.inset(min(look["terminal.padding"] * z, box.w * 0.2, box.h * 0.2))
        columns = max(4, int(inside.w / cell))
        rows = max(1, int(inside.h / height))
        lines = terminal_lines(look, columns, rows, content)
        y, block = inside.y, None
        for i, line in enumerate(lines[-rows:] if len(lines) > rows else lines):
            if line and line[0][0] == "colours":
                part = self._colors(snap, Box(inside.x, y, inside.w, height), look, bright=line[0][3])
                block = Box(part.x, block.y if block else part.y, part.w, part.y + part.h - (block.y if block else part.y))
            elif line and line[0][0] == "logo":
                self._logo(snap, Box(inside.x + cell, y + height * 0.4, (LOGO_WIDTH - 3) * cell, (LOGO_ROWS - 0.6) * height),
                           look)
            else:
                self._runs(snap, line, inside.x, y, cell, height, family, size)
            y += height
        last = lines[-1]
        self._caret(snap, look, Box(inside.x + _length(last) * cell, y - height, cell, height))
        snap.pop()
        return block

    def _cell(self, family: str, size: float) -> tuple[float, float]:
        key = (family, round(size, 1))
        if key not in self._cells:
            _, logical = self.layout("0" * 40, family, size).get_extents()
            self._cells[key] = (max(1.0, logical.width / Pango.SCALE / 40), max(2.0, logical.height / Pango.SCALE))
        return self._cells[key]

    def _runs(self, snap: Gtk.Snapshot, runs: list[Any], x: float, y: float, cell: float, height: float, family: str,
              size: float) -> None:
        for run in runs:
            if len(run) == 3:
                if run[0]:
                    self._separator(snap, *run, Box(x, y, cell, height))
                    x += cell
                continue
            text, color, background, bold = run
            width = len(text) * cell
            if background and background != "normal":
                snap.append_color(rgba(background), rect(Box(x - 0.25, y, width + 0.5, height)))
            if text.strip():
                self.write(snap, self.layout(text, family, size, bold), x, y, color)
            x += width

    def _separator(self, snap: Gtk.Snapshot, shape: str, color: str, background: str, box: Box) -> None:
        """Powerline shapes, drawn, so that they do not depend on a font. "<" is mirrored, "|" a thin line."""
        x, y, w, h = box
        if background and background != "normal":
            snap.append_color(rgba(background), rect(box.inset(-0.2)))
        kind, mark = (shape[:-1], shape[-1]) if shape[-1] in "<>|" else (shape, "")
        if kind == "straight":
            self.fill(snap, Box(x, y, w * (0.12 if mark == "|" else 0.5), h), color)
            return
        near, far = (x + w, x) if mark == "<" else (x, x + w)
        builder = Gsk.PathBuilder()
        builder.move_to(near, y)
        if kind == "round":
            builder.cubic_to(near + (far - near) * 1.25, y, near + (far - near) * 1.25, y + h, near, y + h)
        elif kind == "slanted":
            builder.line_to(far, y) if mark != "<" else builder.line_to(near, y)
            builder.line_to(near, y + h) if mark != "<" else builder.line_to(far, y + h)
            if mark == "<":
                builder.line_to(near, y + h)
        else:
            builder.line_to(far, y + h / 2)
            builder.line_to(near, y + h)
        if mark == "|":
            snap.append_stroke(builder.to_path(), Gsk.Stroke.new(max(0.7, w * 0.12)), rgba(color))
        else:
            builder.close()
            snap.append_fill(builder.to_path(), Gsk.FillRule.WINDING, rgba(color))

    def _colors(self, snap: Gtk.Snapshot, box: Box, look: Look, *, bright: bool) -> Box:
        width = min(box.w, 24 * box.h * 0.9) / 8
        for i in range(8):
            snap.append_color(rgba(look.ansi[i + 8 * bright]), rect(Box(box.x + i * width, box.y, width + 0.3, box.h + 0.3)))
        return Box(box.x, box.y, width * 8, box.h)

    def _logo(self, snap: Gtk.Snapshot, box: Box, look: Look) -> None:
        side = min(box.w, box.h)
        ball = Box(box.x + (box.w - side) / 2, box.y + (box.h - side) / 2, side, side)
        self.shape(snap, RICE, ball, look.theme.get("fetch.logo"))
        self.fill(snap, Box(ball.x + side * 0.32, ball.y + side * 0.62, side * 0.36, side * 0.32),
                  look.theme.get("fetch.logo_shade"))

    def _caret(self, snap: Gtk.Snapshot, look: Look, cell: Box) -> None:
        shape, color = look["terminal.cursor_shape"], look.theme.get("terminal.cursor")
        thin = max(1.0, cell.w * 0.16)
        box = {"beam": Box(cell.x, cell.y, thin, cell.h),
               "underline": Box(cell.x, cell.y + cell.h - thin * 1.3, cell.w, thin * 1.3)}.get(shape, cell)
        self.fill(snap, box, color)

    def files(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float) -> None:
        """An ordinary app in the theme's colours: header, a list, one selected line, a button."""
        family, size = look["fonts.ui"] or "sans-serif", min(20.0, look["fonts.ui_size"]) * POINT * z
        snap.push_rounded_clip(rounded(box, look["niri.corner_radius"] * z))
        snap.append_color(rgba(look.background), rect(box))
        head = Box(box.x, box.y, box.w, 34 * z)
        snap.append_color(rgba(look.surface), rect(head))
        button = Box(head.x + head.w - 50 * z, head.y + 6 * z, 42 * z, head.h - 12 * z)
        self.label(snap, "Files", Box(head.x + 10 * z, head.y, max(0, button.x - head.x - 14 * z), head.h), family, size,
                   look.text,
                   bold=True)
        self.fill(snap, button, look.accent, 7 * z)
        self.label(snap, "New", button, family, size * 0.92, look.accent_text, align=0.5)
        step, y = 27 * z, head.y + head.h + 7 * z
        for i, (name, when) in enumerate((("Pictures", "Today"), ("Music", "Monday"), ("Recipes", "Friday"),
                                          ("Notes.txt", "12 May"), ("Rice.ods", "3 May"), ("Trash", "Empty"))):
            line = Box(box.x + 7 * z, y + i * step, box.w - 14 * z, step - 2 * z)
            if line.y > box.y + box.h:
                break
            if i == 1:
                self.fill(snap, line, look.overlay, 6 * z)
            icon = Box(line.x + 7 * z, line.y + 6.5 * z, 15 * z, 11.5 * z)
            self.fill(snap, icon, look.accent if i < 3 else look.muted, 2.5 * z)
            tail = 58 * z if box.w > 170 * z else 0
            self.label(snap, name, Box(icon.x + 24 * z, line.y, line.w - 36 * z - tail, line.h), family, size,
                       look.muted if i == 5 else look.text)
            if tail:
                self.label(snap, when, Box(line.x + line.w - tail - 6 * z, line.y, tail, line.h), family, size * 0.88,
                           look.subtext,
                           align=1)
        snap.pop()

    # ---- on top
    def bar(self, snap: Gtk.Snapshot, places: Places, look: Look) -> None:
        z, box = places.zoom, places.bar
        family = look["fonts.ui"] or "sans-serif"
        size = 11 * POINT * z * look["bar.font_scale"]
        radius = min(look["bar.radius"] * z, min(box.w, box.h) / 2)
        if look["bar.shadow"]:
            snap.append_outset_shadow(rounded(box, radius), rgba("#000000", 0.4), 0, 2 * z, 0, 10 * z)
        self.fill(snap, box, look.background, radius, look["bar.opacity"])
        self.frame(snap, box, look.border, look["bar.border_width"] * z, radius)
        thick = min(box.w, box.h)
        pad, dot = max(9 * z, radius * 0.5), thick * 0.26
        capsule = look["bar.capsules"]
        if places.upright:
            self._bar_upright(snap, box, look, z, family, size, pad, dot, capsule)
            return
        y = box.y + box.h / 2
        spaces = [(2.6, look.accent), (1, look.subtext), (1, look.muted)]
        x = box.x + pad + (6 * z if capsule else 0)
        length = sum(k * dot for k, _ in spaces) + dot * 0.9 * 2
        inner = Box(box.x, box.y + thick * 0.14, box.w, thick * 0.72)
        if capsule:
            self.fill(snap, Box(x - 7 * z, inner.y, length + 14 * z, inner.h), look.overlay, inner.h / 2)
        for k, color in spaces:
            self.fill(snap, Box(x, y - dot / 2, k * dot, dot), color, dot / 2)
            x += (k + 0.9) * dot
        clock = self.layout("10:42", family, size, True).get_pixel_size()[0]
        middle = Box(box.x + (box.w - clock) / 2, box.y, clock + 1, box.h)
        if capsule:
            self.fill(snap, Box(middle.x - 9 * z, inner.y, clock + 18 * z, inner.h), look.overlay, inner.h / 2)
        self.label(snap, "10:42", middle, family, size, look.text, bold=True)
        percent = self.layout("82 %", family, size * 0.95).get_pixel_size()[0]
        right = box.x + box.w - pad - (6 * z if capsule else 0)
        if capsule:
            self.fill(snap, Box(right - percent - 52 * z, inner.y, percent + 59 * z, inner.h), look.overlay, inner.h / 2)
        self.label(snap, "82 %", Box(right - percent, box.y, percent + 1, box.h), family, size * 0.95, look.subtext)
        self._battery(snap, Box(right - percent - 24 * z, y - 4.5 * z, 17 * z, 9 * z), look, z)
        self._sound(snap, Box(right - percent - 44 * z, y - 5 * z, 12 * z, 10 * z), look)

    def _bar_upright(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float, family: str, size: float, pad: float, dot: float,
                     capsule: bool) -> None:
        x = box.x + box.w / 2
        y = box.y + pad + (6 * z if capsule else 0)
        if capsule:
            self.fill(snap, Box(box.x + box.w * 0.14, y - 7 * z, box.w * 0.72, dot * 6.4 + 14 * z), look.overlay, box.w * 0.36)
        for k, color in ((2.6, look.accent), (1, look.subtext), (1, look.muted)):
            self.fill(snap, Box(x - dot / 2, y, dot, k * dot), color, dot / 2)
            y += (k + 0.9) * dot
        height = self.layout("10", family, size, True).get_pixel_size()[1]
        middle = box.y + box.h / 2 - height
        if capsule:
            self.fill(snap, Box(box.x + box.w * 0.14, middle - 5 * z, box.w * 0.72, height * 2 + 10 * z), look.overlay,
                      box.w * 0.3)
        for i, part in enumerate(("10", "42")):
            self.label(snap, part, Box(box.x, middle + i * height, box.w, height), family, size, look.text, bold=True, align=0.5)
        self._battery(snap, Box(x - 8.5 * z, box.y + box.h - pad - 10 * z, 17 * z, 9 * z), look, z)

    def _battery(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float) -> None:
        self.frame(snap, box, look.subtext, max(0.8, 1.2 * z), 2.5 * z)
        self.fill(snap, Box(box.x + 2.4 * z, box.y + 2.4 * z, (box.w - 4.8 * z) * 0.82, box.h - 4.8 * z), look.success, z)

    def _sound(self, snap: Gtk.Snapshot, box: Box, look: Look) -> None:
        for i, high in enumerate((0.4, 0.7, 1.0)):
            width = box.w / 5
            self.fill(snap, Box(box.x + i * width * 2, box.y + box.h * (1 - high), width, box.h * high), look.subtext, width / 2)

    def launcher(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float) -> None:
        family = look.theme.get("launcher.font") or look["fonts.ui"] or "sans-serif"
        size, radius = 11 * POINT * z, min(look["launcher.radius"] * z, 26 * z)
        snap.append_outset_shadow(rounded(box, radius), rgba("#000000", 0.35), 0, 5 * z, 0, 18 * z)
        self.fill(snap, box, look.background, radius, look["launcher.opacity"])
        width = look["launcher.border_width"]
        self.frame(snap, box, look.accent if look.theme.get("launcher.border_width") else look.border, width * z, radius)
        snap.push_rounded_clip(rounded(box, radius))
        search = Box(box.x + 9 * z, box.y + 9 * z, box.w - 18 * z, 28 * z)
        self.fill(snap, search, look.surface, 7 * z)
        text = self.label(snap, "ri", Box(search.x + 10 * z, search.y, search.w - 20 * z, search.h), family, size, look.text)
        self.fill(snap, Box(search.x + 11 * z + text, search.y + 6 * z, max(1, 1.4 * z), search.h - 12 * z), look.accent)
        apps = [(name, getattr(look, role)) for name, role in APPS]
        top = search.y + search.h + 7 * z
        area = Box(search.x, top, search.w, box.y + box.h - top - 6 * z)
        if look["launcher.layout"] == "grid":
            self._grid(snap, area, look, z, apps, family, size)
        else:
            step = 34 * z
            for i, (name, color) in enumerate(apps[:max(1, round(area.h / step))]):
                line = Box(area.x, area.y + i * step, area.w, step - 3 * z)
                if i == 0:
                    self.fill(snap, line, look.accent, 7 * z)
                left = line.x + 9 * z
                if look["launcher.icons"]:
                    self._app(snap, Box(left, line.y + (line.h - 18 * z) / 2, 18 * z, 18 * z), look, z,
                              look.accent_text if i == 0 else color,
                              look.accent if i == 0 else look.background)
                    left += 27 * z
                self.label(snap, name, Box(left, line.y, line.x + line.w - left - 6 * z, line.h), family, size,
                           look.accent_text if i == 0 else look.text)
        snap.pop()

    def _grid(self, snap: Gtk.Snapshot, area: Box, look: Look, z: float, apps: list, family: str, size: float) -> None:
        across = max(3, int(area.w / (74 * z)))
        wide, high = area.w / across, 66 * z
        for i, (name, color) in enumerate(apps[:across * 2]):
            cell = Box(area.x + i % across * wide, area.y + i // across * high, wide - 4 * z, high - 4 * z)
            if i == 0:
                self.fill(snap, cell, look.accent, 8 * z)
            if look["launcher.icons"]:
                self._app(snap, Box(cell.x + cell.w / 2 - 13 * z, cell.y + 7 * z, 26 * z, 26 * z), look, z,
                          look.accent_text if i == 0 else color, look.accent if i == 0 else look.background)
            self.label(snap, name, Box(cell.x + 2 * z, cell.y + 36 * z, cell.w - 4 * z, 20 * z), family, size * 0.8,
                       look.accent_text if i == 0 else look.text, align=0.5)

    def _app(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float, color: str, under: str) -> None:
        self.fill(snap, box, color, box.w * 0.28)
        self.shape(snap, RICE, box.inset(box.w * 0.2), under, 0.85)

    def note(self, snap: Gtk.Snapshot, box: Box, look: Look, z: float) -> None:
        family, size = look["fonts.ui"] or "sans-serif", 11 * POINT * z
        radius = min(look["notifications.radius"] * z, box.h / 2)
        snap.append_outset_shadow(rounded(box, radius), rgba("#000000", 0.35), 0, 4 * z, 0, 14 * z)
        self.fill(snap, box, look.surface, radius)
        self.frame(snap, box, look.accent, look["notifications.border_width"] * z, radius)
        icon = Box(box.x + 12 * z, box.y + (box.h - 28 * z) / 2, 28 * z, 28 * z)
        self.shape(snap, RICE, icon, look.accent)
        left = icon.x + icon.w + 11 * z
        text = Box(left, box.y + 9 * z, box.x + box.w - left - 8 * z, 20 * z)
        self.label(snap, look.theme.name, text, family, size, look.text, bold=True)
        self.label(snap, "Lunch is ready", text._replace(y=text.y + 20 * z), family, size * 0.94, look.subtext)

    def cursor(self, snap: Gtk.Snapshot, places: Places, look: Look, pictures: Pictures) -> None:
        z, target = places.zoom, places.launcher or places.files
        size = look["cursor.size"] * z * 1.15
        x, y = target.x + target.w * 0.76, target.y + 60 * z
        if pictures.cursor:
            scale = size / max(1, pictures.cursor_drawn_for)
            hot = pictures.cursor_hot
            snap.append_texture(pictures.cursor, rect(Box(x - hot[0] * scale, y - hot[1] * scale,
                                                          pictures.cursor.get_width() * scale,
                                                          pictures.cursor.get_height() * scale)))
            return
        builder = Gsk.PathBuilder()
        points = ((0, 0), (0, 17), (4, 13.4), (6.6, 19.4), (9.4, 18.2), (6.9, 12.4), (12.2, 12))
        builder.move_to(*points[0])
        for point in points[1:]:
            builder.line_to(*point)
        builder.close()
        path = builder.to_path()
        snap.save()
        snap.translate(Graphene.Point().init(x, y))
        snap.scale(size / 24, size / 24)
        stroke = Gsk.Stroke.new(2)
        stroke.set_line_join(Gsk.LineJoin.ROUND)
        snap.append_stroke(path, stroke, rgba("#ffffff"))
        snap.append_fill(path, Gsk.FillRule.WINDING, rgba("#111111"))
        snap.restore()
