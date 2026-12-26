"""The live preview: a small desktop that follows every edit, and leads to the page for whatever part of it you click."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from gi.repository import Gdk, GLib, Gtk

from onigiri import images
from onigiri.ctx import Ctx
from onigiri.gui import dialogs, xcursor
from onigiri.gui.desk import USUAL
from onigiri.gui.scene import Look, Painter, Pictures, Region, rounded
from onigiri.gui.work import Jobs
from onigiri.theme import Theme

WALLPAPER_WIDTH = 1280
CARD_WIDTH, CARD_SHAPE = 148, 0.64
_DECODING = threading.Semaphore(3)  # a gallery asks for many pictures at once; other work should not have to wait for them


def load_pictures(ctx: Ctx, theme: Theme, desk: Mapping[str, Any], width: int = WALLPAPER_WIDTH) -> Pictures:
    """Reads and decodes files, so not on the main loop."""
    with _DECODING:
        return _load(ctx, theme, desk, width)


def _load(ctx: Ctx, theme: Theme, desk: Mapping[str, Any], width: int) -> Pictures:
    look, found = Look(theme, desk), Pictures()
    path = theme.wallpaper()
    if path is None and desk.get("wallpaper.path"):
        path = Path(desk["wallpaper.path"])
    small = images.thumbnail(ctx, path, width) if path else None
    if small:
        found.wallpaper = texture(small)
    arrow = xcursor.load(ctx, look["cursor.theme"], look["cursor.size"]) if look["cursor.theme"] else None
    if arrow:
        found.cursor = Gdk.MemoryTexture.new(arrow.width, arrow.height, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                             GLib.Bytes.new(arrow.data), arrow.width * 4)
        found.cursor_hot, found.cursor_drawn_for = arrow.hot, max(arrow.size, 1)
    return found


def texture(path: Any) -> Gdk.Texture | None:
    """None instead of an error: a picture that cannot be shown is no reason to stop."""
    try:
        return Gdk.Texture.new_from_filename(str(path))
    except GLib.Error:
        return None


def texture_of(data: bytes | None) -> Gdk.Texture | None:
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data)) if data else None
    except GLib.Error:
        return None


def words(theme: Theme) -> str:
    """The picture for people who cannot see it."""
    colors = ", ".join(f"{role} {theme[f'colors.{role}']}" for role in ("background", "text", "accent"))
    return f"Preview of {dialogs.clean(theme.name, 60)}: {theme.mode}, {colors}"


class Preview(Gtk.Widget):
    """Shows one theme. The render node is kept until something changes, so scrolling past many of them costs nothing."""

    __gtype_name__ = "OnigiriPreview"

    def __init__(self, *, card: bool = False, go: Callable[[str], None] | None = None):
        super().__init__(accessible_role=Gtk.AccessibleRole.IMG, overflow=Gtk.Overflow.HIDDEN)
        self.add_css_class("preview")
        self.card = card
        self.content = "ls"
        self.regions: list[Region] = []
        self._look: Look | None = None
        self._pictures = Pictures()
        self._painter: Painter | None = None
        self._node: tuple[tuple[int, int], Any] | None = None
        self._pointed: Region | None = None
        self._go = go
        if go:
            self._listen_to_pointer()

    # ---- what is shown
    def show(self, theme: Theme, desk: Mapping[str, Any] = USUAL, change: tuple[str, Any, Any] | None = None) -> None:
        self._look = Look(theme, desk, change)
        self.update_property([Gtk.AccessibleProperty.LABEL], [words(theme)])
        self.refresh()

    def set_pictures(self, pictures: Pictures) -> None:
        self._pictures = pictures
        self.refresh()

    def set_content(self, content: str) -> None:
        if content != self.content:
            self.content = content
            self.refresh()

    def refresh(self) -> None:
        self._node = None
        self.queue_draw()

    # ---- size: cards share the width of the gallery and keep the shape of a screen
    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH if self.card else Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        if not self.card:
            return 0, 0, -1, -1
        size = CARD_WIDTH if orientation == Gtk.Orientation.HORIZONTAL else round(max(for_size, CARD_WIDTH) * CARD_SHAPE)
        return size, size, -1, -1

    # ---- drawing
    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        size = (self.get_width(), self.get_height())
        if not self._look or min(size) < 24:
            return
        if not self._node or self._node[0] != size:
            self._node = (size, self.draw(*size))
            if self._pointed:
                self._point(None)
        if self._node[1]:
            snapshot.append_node(self._node[1])
        if self._pointed:
            snapshot.append_border(rounded(self._pointed.box.inset(1), 8), [2] * 4, [self.get_color()] * 4)

    def draw(self, width: int, height: int) -> Any:
        """The desktop as one render node."""
        assert self._look
        if not self._painter:
            self._painter = Painter(self.get_pango_context())
        inner = Gtk.Snapshot()
        self.regions = self._painter.paint(inner, width, height, self._look, self._pictures, content=self.content, card=self.card)
        return inner.to_node()

    def do_system_setting_changed(self, setting: Gtk.SystemSetting) -> None:
        if self._painter:
            self._painter.forget()
        Gtk.Widget.do_system_setting_changed(self, setting)
        self.refresh()

    # ---- clicking a part leads to its page
    def _listen_to_pointer(self) -> None:
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda _, x, y: self._point(self.region_at(x, y)))
        motion.connect("leave", lambda _: self._point(None))
        self.add_controller(motion)
        click = Gtk.GestureClick()
        click.connect("released", self._clicked)
        self.add_controller(click)

    def region_at(self, x: float, y: float) -> Region | None:
        return next((region for region in self.regions if region.box.holds(x, y)), None)

    def _point(self, region: Region | None) -> None:
        if region == self._pointed:
            return
        self._pointed = region
        self.set_tooltip_text(f"{region.label}. Click to change it." if region else None)
        self.set_cursor_from_name("pointer" if region else None)
        self.queue_draw()

    def _clicked(self, gesture: Gtk.GestureClick, presses: int, x: float, y: float) -> None:
        region = self.region_at(x, y)
        if region and self._go:
            self._go(region.page)


class PictureLoader:
    """Loads what a preview needs in the background, and only if it is not the same as before."""

    def __init__(self, ctx: Ctx, jobs: Jobs, preview: Preview, name: str, width: int = WALLPAPER_WIDTH):
        self.ctx, self.jobs, self.preview, self.name, self.width = ctx, jobs, preview, name, width
        self._shown: Any = None

    def update(self, theme: Theme, desk: Mapping[str, Any]) -> None:
        look = Look(theme, desk)
        path = theme.wallpaper() or desk.get("wallpaper.path")
        wanted = (str(path), look["cursor.theme"], look["cursor.size"])
        if wanted == self._shown:
            return
        self._shown = wanted
        self.jobs.look(self.name, lambda: load_pictures(self.ctx, theme, desk, self.width), self.preview.set_pictures,
                       lambda error: None)
