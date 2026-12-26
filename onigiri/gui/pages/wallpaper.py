"""The wallpaper, and the colours that are in it."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from gi.repository import Gdk, Gio, Gtk

from onigiri import images, schema
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page
from onigiri.gui.preview import texture


class PAGE(Page):
    title = "Wallpaper"
    intro = "Choose a picture, or drop one here. Noctalia, awww or swaybg shows it, whichever you use."

    def groups(self) -> Iterable[Gtk.Widget]:
        self._shown: object = ()
        self._picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, height_request=170, can_shrink=True)
        self._picture.add_css_class("screen")
        self._picture.set_overflow(Gtk.Overflow.HIDDEN)
        self._empty = dialogs.nothing_yet("Drop a picture here",
                                          "This theme has no wallpaper yet. Until it has one, yours stays.")
        self._empty.add_css_class("capture")
        self._name = dialogs.label("", "caption", "dim-label", xalign=0.5)
        self._wrong = dialogs.label("", "error", xalign=0.5)
        self._choose = dialogs.button("Choose a picture", "", "", self.choose, "pill")
        self._remove = dialogs.button("Leave my wallpaper alone", "", "", lambda: self.editor.unset("wallpaper.path"), "pill")
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        buttons.append(self._choose)
        buttons.append(self._remove)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for widget in (self._picture, self._empty, self._name, self._wrong, buttons):
            box.append(widget)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._dropped)
        box.add_controller(drop)
        yield box

        self._take = dialogs.button("Take colours", "", "Replace the colours of this theme with ones from the picture", self.take)
        self._mode = Gtk.DropDown.new_from_strings(["Dark", "Light"])
        self._mode.set_valign(Gtk.Align.CENTER)
        self._mode.update_property([Gtk.AccessibleProperty.LABEL], ["Dark or light colours"])
        self._from = dialogs.row("Colours from this picture", "All colours of the theme change. Undo brings them back.",
                                 self._mode, self._take)
        self._colors = dialogs.group("", "", self._from)
        yield self._colors
        yield self.settings([schema.field("wallpaper.fit")])

    def choose(self) -> None:
        now = self.editor.theme.wallpaper()
        dialogs.choose_file(self.window, "Choose a wallpaper", dialogs.PICTURES, self.set, now.parent if now else
                            self.window.ctx.home / "Pictures")

    def _dropped(self, _: Gtk.DropTarget, files: Gdk.FileList, x: float, y: float) -> bool:
        paths = [file.get_path() for file in files.get_files() if isinstance(file, Gio.File) and file.get_path()]
        if paths:
            self.set(Path(paths[0]))
        return bool(paths)

    def set(self, path: Path) -> None:
        """Only pictures that can be read become the wallpaper."""
        slug = self.editor.theme.slug

        def done(_: object) -> None:
            if self.editor.theme.slug == slug:  # a slow disk may have taken longer than opening another theme
                self.window.attempt(lambda: self.editor.set("wallpaper.path", str(path)), "This file cannot be the wallpaper")

        self.window.jobs.look("check picture", lambda: images.check_image(path), done,
                              lambda error: self.window.show_error(error, "This file cannot be the wallpaper"))

    def take(self) -> None:
        path, mode = self.editor.theme.wallpaper(), ("dark", "light")[self._mode.get_selected()]
        if not path:
            return
        slug = self.editor.theme.slug

        def done(values: dict[str, str]) -> None:
            if self.editor.theme.slug == slug:
                self.editor.set_many(values)
                self.window.toast("Colours taken from the picture.", "Undo", lambda taken=self.editor.theme: undo(taken))

        def undo(taken: object) -> None:
            if self.editor.theme is taken:
                self.editor.undo()
            else:
                self.window.toast("You have changed more since then. Undo step by step with the arrow at the top.")

        self.window.jobs.look("take colours", lambda: images.palette(path, mode), done)

    def refresh(self) -> None:
        super().refresh()
        theme = self.editor.theme
        path = theme.wallpaper()
        if path == self._shown:
            return
        self._shown = path
        self._mode.set_selected(0 if theme.dark else 1)
        for widget, on in ((self._empty, not path), (self._remove, bool(path)), (self._colors, bool(path)),
                           (self._name, bool(path)), (self._picture, False), (self._wrong, False)):
            widget.set_visible(on)
        if not path:
            self.window.jobs.forget("wallpaper")
            return
        ctx = self.window.ctx
        self._name.set_label(dialogs.clean(ctx.tilde(path)))

        def work() -> tuple[tuple[int, int], Gdk.Texture | None]:
            size = images.check_image(path)
            small = images.thumbnail(ctx, path, 900)
            return size, texture(small) if small else None

        def done(found: tuple[tuple[int, int], Gdk.Texture | None]) -> None:
            (width, height), picture = found
            self._name.set_label(f"{dialogs.clean(ctx.tilde(path))}, {width} × {height}")
            self._picture.set_paintable(picture)
            self._picture.set_visible(picture is not None)
            self._picture.set_alternative_text(f"The wallpaper {path.name}")

        def failed(error: BaseException) -> None:
            self._wrong.set_label(dialogs.sentence(getattr(error, "message", str(error))))
            self._wrong.set_visible(True)

        self.window.jobs.look("wallpaper", work, done, failed)
