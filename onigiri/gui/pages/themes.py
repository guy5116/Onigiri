"""All themes as small desktops, and what can be done with a whole theme."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from onigiri import images, keys, share
from onigiri.errors import OnigiriError, ThemeError
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page
from onigiri.gui.pages.colors import swatches
from onigiri.gui.preview import PictureLoader, Preview, texture, texture_of
from onigiri.gui.scene import Pictures
from onigiri.theme import Theme, parse

MODES = (("As it suits the picture", None), ("Dark", "dark"), ("Light", "light"))


class Card(Gtk.FlowBoxChild):
    """One theme. Enter or a click opens it; the menu has the rest."""

    __gtype_name__ = "OnigiriCard"

    def __init__(self, page: PAGE, theme: Theme):
        super().__init__()
        self.add_css_class("theme")
        self.page, self.theme = page, theme
        self._shown: Any = None
        self.preview = Preview(card=True)
        self.loader = PictureLoader(page.window.ctx, page.window.jobs, self.preview, f"card {theme.slug}", 480)
        self._name = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, use_markup=False)
        self._name.add_css_class("heading")
        self._badge = dialogs.label("In use", "badge", wrap=False)
        self._badge.set_valign(Gtk.Align.CENTER)
        more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=page.menu(theme), valign=Gtk.Align.CENTER,
                              tooltip_text=f"More for {dialogs.clean(theme.name, 60)}")
        dialogs.spoken(more, f"More for {dialogs.clean(theme.name, 60)}")
        more.add_css_class("flat")
        line = Gtk.Box(spacing=4, margin_start=6)
        for widget in (self._name, self._badge, more):
            line.append(widget)
        self._box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._box.add_css_class("theme-card")
        self._box.append(self.preview)
        self._box.append(line)
        self.set_child(self._box)
        if theme.description:
            self.set_tooltip_text(dialogs.clean(theme.description, 200))
        self.show_theme(theme)

    def show_theme(self, theme: Theme) -> None:
        """For the theme that is open this is the edited one; self.theme stays the saved one."""
        window = self.page.window
        used, opened = theme.slug == window.current, theme.slug == window.editor.theme.slug
        if (theme, used, opened) == self._shown:  # painting all cards takes a moment, and this runs whenever something changes
            return
        self._shown = theme, used, opened
        self.preview.show(theme)
        self.loader.update(theme, {})
        name = dialogs.clean(theme.name, 60)
        self._name.set_label(name)
        self._badge.set_visible(used)
        (self._box.add_css_class if opened else self._box.remove_css_class)("open")
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             [f"{name}, {theme.mode}{', in use' if used else ''}{', open here' if opened else ''}"])


class PAGE(Page):
    title = "Themes"
    intro = "Click one to try it on in the preview. Your desktop only changes when you apply it, and a backup is made first."

    def build(self) -> Gtk.Widget:
        self.cards: dict[str, Card] = {}
        self._filled: Any = None
        self._actions()
        tools = Adw.WrapBox(child_spacing=8, line_spacing=8)
        tools.append(dialogs.button("New from a picture", "insert-image-symbolic", "", self.new_from_picture))
        tools.append(dialogs.button("Import", "document-open-symbolic", "", self.choose_import))
        self._place = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._place.append(Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER))
        widget = self.scrolled((tools, self._place), 940)
        self.load()
        return widget

    def _actions(self) -> None:
        group = Gio.SimpleActionGroup()
        for name, run in (("duplicate", self.duplicate), ("rename", self.rename),
                          ("export", self.export), ("delete", self.delete)):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _, slug, run=run: run(slug.get_string()))
            group.add_action(action)
        self.window.insert_action_group("theme", group)

    def menu(self, theme: Theme) -> Gio.Menu:
        library = self.editor.library
        menu = Gio.Menu()
        entries = [("Duplicate…", "duplicate")]
        if not theme.builtin:
            entries.append(("Rename…", "rename"))
        entries.append(("Export…", "export"))
        if not theme.builtin:
            entries.append(("Back to the original…" if library.is_builtin(theme.slug) else "Delete…", "delete"))
        for words, action in entries:
            item = Gio.MenuItem.new(words, None)
            item.set_action_and_target_value(f"theme.{action}", GLib.Variant.new_string(theme.slug))
            menu.append_item(item)
        return menu

    # ---- the gallery
    def load(self) -> None:
        library = self.editor.library
        self.window.jobs.look("gallery", lambda: list(library.all()), self._fill)

    def _fill(self, themes: list[Theme | ThemeError]) -> None:
        """Only if something is different: this runs whenever the window gets the focus."""
        now = [self.window.current, *(t if isinstance(t, Theme) else (t.message, t.hint) for t in themes)]
        if now == self._filled:
            self.refresh()
            return
        self._filled = now
        while child := self._place.get_first_child():
            self._place.remove(child)
        self.cards = {}
        good = [theme for theme in themes if isinstance(theme, Theme)]
        first = self.window.current or self.editor.theme.slug  # the one in use; before there is one, the one that is open
        good.sort(key=lambda theme: theme.slug != first)
        for title, some in (("Yours", [t for t in good if not t.builtin]), ("Included", [t for t in good if t.builtin])):
            if some:
                self._place.append(self._gallery(title, some))
        broken = [error for error in themes if isinstance(error, ThemeError)]
        if broken:
            rows = [dialogs.row(dialogs.sentence(error.message), error.hint) for error in broken]
            for row in rows:
                row.set_title_lines(0)
            self._place.append(dialogs.group("Cannot be loaded", "", *rows))
        self.refresh()

    def _gallery(self, title: str, themes: list[Theme]) -> Gtk.Widget:
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=4, row_spacing=6,
                           column_spacing=4, activate_on_single_click=True)
        flow.connect("child-activated", lambda _, card: self.open(card.theme.slug))
        for theme in themes:
            self.cards[theme.slug] = card = Card(self, theme)
            flow.append(card)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(dialogs.label(title, "heading"))
        box.append(flow)
        return box

    def refresh(self) -> None:
        mine = self.editor.theme
        for slug, card in self.cards.items():
            card.show_theme(mine if slug == mine.slug else card.theme)

    def disk_changed(self) -> None:
        self.load()

    def open(self, slug: str) -> None:
        if slug != self.editor.theme.slug:
            self.window.open_theme(slug)

    # ---- one theme
    def _name(self, slug: str) -> str:
        return self.cards[slug].theme.name if slug in self.cards else slug

    def duplicate(self, slug: str) -> None:
        def make(name: str) -> None:
            library = self.editor.library
            made = library.create(name, library.load(slug))
            self.load()
            self.window.open_theme(made.slug, lambda: self.window.toast(f"{made.name} is ready to be changed."))

        self.window.ask_name("Duplicate theme", f"{self._name(slug)} 2", "Duplicate", make)

    def rename(self, slug: str) -> None:
        def store(name: str) -> None:
            library = self.editor.library
            library.save(replace(library.load(slug), name=name, _cache={}))
            if slug == self.editor.theme.slug:
                self.editor.open(slug)
            self.load()

        def begin() -> None:
            self.window.ask_name("Rename theme", self._name(slug), "Rename", store, f"In the terminal it is still called {slug}.")

        if slug == self.editor.theme.slug:
            self.window.settle(begin)
        else:
            begin()

    def delete(self, slug: str) -> None:
        library, name = self.editor.library, dialogs.clean(self._name(slug), 60)
        original = library.is_builtin(slug)
        if not original and slug == self.window.current:
            dialogs.tell(self.window, f"{name} is in use", "Apply another theme first, then you can delete this one.")
            return

        def answered(_: str) -> None:
            library.delete(slug)
            if slug == self.editor.theme.slug:
                self.editor.open(slug if original else self.window.current or "ume")
                self.window.read_state()
            self.load()
            self.window.toast(f"{name} is back to the original." if original else f"{name} is deleted.")

        if original:
            dialogs.ask(self.window, f"Bring back the original {name}?", "Your changes to this theme are dropped for good. "
                        "Your desktop stays as it is until you apply.", [("yes", "Drop my changes", "destructive")], answered)
        else:
            dialogs.ask(self.window, f"Delete {name}?",
                        "The theme and its wallpaper copy are deleted for good. Export it first if "
                        "you may want it back.", [("yes", "Delete", "destructive")], answered)

    def export(self, slug: str) -> None:
        def store(path: Path) -> None:
            self.window.change("Exporting the theme", lambda: share.export_theme(self.window.ctx, slug, path),
                               lambda made: self.window.toast(f"Exported to {self.window.ctx.tilde(made)}."))

        def begin() -> None:
            dialogs.choose_target(self.window, "Export theme", f"{slug}{share.SUFFIX}", store)

        if slug == self.editor.theme.slug:
            self.window.settle(begin, question="Save your edits before the export?")
        else:
            begin()

    # ---- new ones
    def new_from_picture(self) -> None:
        dialogs.choose_file(self.window, "Choose a picture", dialogs.PICTURES, lambda path: FromPicture(self, path),
                            self.window.ctx.home / "Pictures")

    def choose_import(self) -> None:
        dialogs.choose_file(self.window, "Import a theme", dialogs.THEMES, self.import_file)

    def import_file(self, path: Path) -> None:
        ctx = self.window.ctx

        def work() -> tuple[share.Incoming, Gdk.Texture | None]:
            incoming = share.inspect_theme(ctx, path)
            return incoming, texture_of(incoming.wallpaper)

        self.window.jobs.look("import", work, lambda found: Import(self, *found),
                              lambda error: self.window.show_error(error, "This file cannot be imported"))

    def made(self, theme: Theme, words: str) -> None:
        self.load()
        self.window.open_theme(theme.slug, lambda: self.window.toast(words))

    # ---- for dev/gui-shot
    def shoot_new(self) -> None:
        FromPicture(self, self.window.ctx.home / "Pictures/evening.png")

    def shoot_import(self) -> None:
        ctx = self.window.ctx
        binds = {"Mod+Shift+T": 'spawn "kitty" "--hold"', "Mod+G": "toggle-overview", "Mod+Y": "center-column"}
        theme = replace(self.editor.snapshot(), slug="umeboshi", name="Umeboshi", author="A friend", _cache={})
        path = ctx.own_cache / "umeboshi.toml"
        from onigiri.theme import dump

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(theme.with_values({"keys.binds": binds})) + '\n[surprise]\nnoise = "loud"\n')
        self.import_file(path)


class Sheet(Adw.Dialog):
    """A dialog with a preview on top, a name, and one button that creates a theme."""

    __gtype_name__ = "OnigiriSheet"

    def __init__(self, page: PAGE, title: str, words: str, name: str):
        super().__init__(title=title, content_width=480, content_height=720)
        self.page, self.window = page, page.window
        dialogs.let_go(self, page.window.jobs, "palette")
        self.preview = Preview(card=True)
        self.entry = Adw.EntryRow(title="Name", text=name, max_length=60, activates_default=True)
        self.entry.connect("changed", lambda _: self.check())
        self.wrong = dialogs.label("", "error", "caption")
        self.wrong.set_visible(False)
        self.button = dialogs.button(words, "", "", self.create, "suggested-action", "pill")
        self.button.set_halign(Gtk.Align.CENTER)
        self.button.set_margin_top(8)
        self.button.set_margin_bottom(12)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=14, margin_end=14, margin_top=4,
                           margin_bottom=14)
        self.box.append(self.preview)
        self.box.append(dialogs.group("", "", self.entry))
        self.box.append(self.wrong)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        view.add_bottom_bar(self.button)
        self.set_child(view)
        self.set_default_widget(self.button)

    def check(self) -> None:
        self.button.set_sensitive(bool(self.entry.get_text().strip()))
        self.wrong.set_visible(False)

    def make(self, name: str) -> Theme:
        raise NotImplementedError

    def create(self) -> None:
        """The name may be taken: then the dialog stays open and says so."""
        name, words = self.entry.get_text().strip(), self.get_title()

        def wait(on: bool) -> None:
            self.button.set_sensitive(not on)
            self.set_can_close(not on)

        def failed(error: BaseException) -> None:
            wait(False)
            if isinstance(error, OnigiriError):
                self.wrong.set_label(dialogs.sentence(f"{error.message}. {error.hint.replace(' with --name', '')}"))
                self.wrong.set_visible(True)
                self.entry.grab_focus()
            else:
                self.window.show_error(error)

        def done(theme: Theme) -> None:
            wait(False)
            self.close()
            self.page.made(theme, f"{theme.name} is open now. Look at it, then apply it.")

        wait(self.window.change(words, lambda: self.make(name), done, failed))


class FromPicture(Sheet):
    """Colours from a picture, shown before anything is created."""

    __gtype_name__ = "OnigiriFromPicture"

    def __init__(self, page: PAGE, path: Path):
        super().__init__(page, "New from a picture", "Create theme", _title(path))
        self.path = path
        self.theme: Theme | None = None
        self._mode = Gtk.DropDown.new_from_strings([words for words, _ in MODES])
        self._mode.set_valign(Gtk.Align.CENTER)
        self._mode.connect("notify::selected", lambda *_: self.look())
        self._keep = Gtk.Switch(valign=Gtk.Align.CENTER)
        opened = dialogs.clean(self.window.editor.theme.name, 40)
        self._swatches = Adw.Bin(halign=Gtk.Align.CENTER)
        self.box.insert_child_after(self._swatches, self.preview)
        self.box.append(dialogs.group("", "", dialogs.row("Dark or light", "", self._mode),
                                      dialogs.row("Keep everything else", f"Shapes, fonts and hotkeys from {opened}", self._keep,
                                                  activate=self._keep)))
        self.button.set_sensitive(False)
        self.present(self.window)
        self.look()

    def look(self) -> None:
        mode, path, ctx = MODES[self._mode.get_selected()][1], self.path, self.window.ctx

        def work() -> tuple[dict[str, str], Gdk.Texture | None]:
            small = images.thumbnail(ctx, path, 960)
            return images.palette(path, mode), texture(small) if small else None

        def failed(error: BaseException) -> None:
            self.close()
            self.window.show_error(error, "This picture cannot be used")

        self.window.jobs.look("palette", work, self._show, failed)

    def _show(self, found: tuple[dict[str, str], Gdk.Texture | None]) -> None:
        values, picture = found
        start = parse('[colors]\nbackground="#000"\ntext="#fff"\naccent="#f00"\n', "new")
        self.theme = start.with_values({**values, "wallpaper.path": str(self.path)})
        self.preview.show(self.theme, self.window.desk)
        self.preview.set_pictures(Pictures(wallpaper=picture))
        self._swatches.set_child(swatches(self.theme, 26))
        self.check()

    def check(self) -> None:
        super().check()
        self.button.set_sensitive(self.theme is not None and bool(self.entry.get_text().strip()))

    def make(self, name: str) -> Theme:
        assert self.theme
        theme = self.window.editor.theme.repainted(self.theme.values) if self._keep.get_active() else self.theme
        return self.window.editor.library.create(name, theme)


def _title(path: Path) -> str:
    """evening_at-the sea.jpg -> Evening at the sea"""
    text = " ".join(path.stem.replace("_", " ").replace("-", " ").split())[:40]
    return dialogs.clean(text[:1].upper() + text[1:]) or "New theme"


class Import(Sheet):
    """What is in a shared theme, before it is added. Hotkeys that start programs stay out unless they are asked for."""

    __gtype_name__ = "OnigiriImport"

    def __init__(self, page: PAGE, incoming: share.Incoming, picture: Gdk.Texture | None):
        theme = incoming.theme
        super().__init__(page, "Import a theme", "Import", dialogs.clean(theme.name, 60))
        self.incoming = incoming
        self.preview.show(theme, self.window.desk)
        self.preview.set_pictures(Pictures(wallpaper=picture))
        self._allow = Gtk.Switch(valign=Gtk.Align.CENTER)
        about = [dialogs.row("Made by", theme.author or "Not named")]
        if theme.description:
            about.append(dialogs.row("Description", theme.description))
        about.append(dialogs.row("Wallpaper", "Comes with the theme" if incoming.wallpaper else "None"))
        self.box.append(dialogs.group("About", "This is what the file says about itself. Nobody has checked it.", *about))
        if theme.warnings:
            self.box.append(dialogs.group("Left out", "", *(self._line(dialogs.sentence(text)) for text in theme.warnings)))
        if incoming.care:
            self.box.append(dialogs.group("Look twice", "", *(self._line(dialogs.sentence(text)) for text in incoming.care)))
        if incoming.commands:
            self.box.append(self._commands(incoming.commands))
        binds = theme.get("keys.binds") or {}
        if binds:
            self.box.append(self._keys(binds))
        self.present(self.window)

    @staticmethod
    def _line(text: str) -> Gtk.Widget:
        made = dialogs.row(text)
        made.set_title_lines(0)
        return made

    def _commands(self, commands: dict[str, str]) -> Gtk.Widget:
        rows: list[Gtk.Widget] = [dialogs.row("Keep them", "Only if you trust whoever made this theme", self._allow,
                                              activate=self._allow)]
        for combo, action in commands.items():
            made = dialogs.row(combo)
            made.set_subtitle(keys.readable(action))  # however long it is: the end is where something could hide
            made.add_css_class("monospace")
            rows.append(made)
        return dialogs.group("Hotkeys that start programs", "They are left out, because they could start anything.", *rows)

    @staticmethod
    def _keys(binds: dict[str, str]) -> Gtk.Widget:
        made = dialogs.fold(f"{len(binds)} {'hotkey' if len(binds) == 1 else 'hotkeys'}",
                            "They win over the ones in your niri config")
        for combo, action in binds.items():
            made.add_row(dialogs.row(combo, keys.describe(action)))
        return dialogs.group("Hotkeys", "", made)

    def make(self, name: str) -> Theme:
        return share.import_theme(self.window.ctx, self.incoming, allow_commands=self._allow.get_active(), name=name)


