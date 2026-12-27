"""The window: pages on the left, the preview always in sight, and one button that leads to a change of the desktop.

It also holds what the pages share: the editor, the engine, the background jobs, and what the desktop looks like now.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from onigiri import __version__
from onigiri.ctx import Ctx
from onigiri.engine import Engine, Outcome
from onigiri.errors import BackupError, ConflictError, OnigiriError
from onigiri.gui import desk, dialogs
from onigiri.gui.pages import PAGES, Entry, find
from onigiri.gui.preview import PictureLoader, Preview
from onigiri.gui.state import Editor
from onigiri.gui.work import Done, Failed, Jobs
from onigiri.theme import Library, Theme

FIRST = "ume"
SHORTCUTS = hasattr(Adw, "ShortcutsDialog")  # since libadwaita 1.8
WIDE, SIDE_BY_SIDE = 1000, 720  # from these widths on: with sidebar; with the preview next to the page instead of above it


def first_theme(ctx: Ctx, engine: Engine) -> str:
    """The theme in use, else a good one to start with, else any that loads."""
    library = Library(ctx)
    for slug in dict.fromkeys([engine.state()["theme"], FIRST, *library.slugs()]):
        try:
            if slug:
                library.load(slug)
                return slug
        except OnigiriError:  # damaged, or not yours to read
            continue
    raise OnigiriError("not one theme can be loaded", "See what is wrong with: onigiri doctor")


class Window(Adw.ApplicationWindow):
    __gtype_name__ = "OnigiriWindow"

    def __init__(self, app: Adw.Application, ctx: Ctx, page: str | None = None):
        super().__init__(application=app, title="Onigiri", default_width=1200, default_height=800, width_request=360,
                         height_request=420)
        self.ctx = ctx
        self.engine = Engine(ctx, lambda text: GLib.idle_add(self._progressed, text))
        self.jobs = Jobs(lambda task: GLib.idle_add(lambda: task() and False), self.show_error)
        self.editor = Editor(ctx, first_theme(ctx, self.engine))
        self.yours: dict[str, Any] = {}  # settings as you have them without a theme, as far as that is known
        self.desk: dict[str, Any] = dict(desk.USUAL)  # the same, with a guess for all others
        self.on_progress: Callable[[str], None] = lambda text: None
        self.current = ""  # slug of the theme in use
        self._applied = ""  # its look when it was applied
        self._pages: dict[str, Any] = {}
        self._page: Any = None
        self._stale: set[str] = set()  # pages that have not seen the last edits
        self._unread: set[str] = set()  # pages that have not looked at the disk since something changed there
        self._closing = self._wants_to_close = False
        self.danger = ""  # set while the computer should not be restarted
        self._told_danger = False
        self._confessing = False  # an unexpected error is on the screen
        self._monitors: dict[Path, Gio.FileMonitor] = {}
        self._look_later = 0
        self._build()
        self._actions(app)
        self.editor.listen(self._edited)
        self.jobs.listen(self._busy_changed)
        self.read_state()
        self._edited()
        self._watch()
        self.go(page or ("colors" if self.current else "themes"))
        self.connect("close-request", self._close)
        self.connect("notify::is-active", lambda *_: self.look_at_disk() if self.is_active() else None)
        self.jobs.look("desk", lambda: desk.look_around(ctx), self._looked_around, lambda error: None)

    # ---- putting it together
    def _build(self) -> None:
        self.preview = Preview(go=self.go)
        self.preview.set_hexpand(True)
        self.preview.set_vexpand(True)
        self._loader = PictureLoader(self.ctx, self.jobs, self.preview, "preview pictures")
        self._preview_frame = Adw.Bin(child=self.preview)
        self._preview_frame.add_css_class("preview-frame")
        self._stack = Gtk.Stack(hexpand=True, vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE,
                                transition_duration=120)
        self._layouts()

        self._banner = Adw.Banner(use_markup=False)
        self._banner.connect("button-clicked", lambda _: self._banner_action())
        self._banner_action: Callable[[], Any] = lambda: None
        self._told = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        above = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for part in (self._banner, self._told, self._views):
            above.append(part)
        self.toasts = Adw.ToastOverlay(child=above)

        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(self._header())
        self._low = dialogs.button("Review and apply", "", "", self.review, "suggested-action", "pill")
        bottom = Gtk.Box(margin_top=6, margin_bottom=8, halign=Gtk.Align.CENTER)
        bottom.append(self._low)
        view.add_bottom_bar(bottom)
        view.set_reveal_bottom_bars(False)
        self._view = view

        self._split = Adw.NavigationSplitView(min_sidebar_width=196, max_sidebar_width=230, sidebar_width_fraction=0.18,
                                              show_content=True)
        self._split.set_sidebar(Adw.NavigationPage(title="Onigiri", child=self._sidebar(), tag="pages"))
        self._content = Adw.NavigationPage(title="Onigiri", child=view, tag="page")
        self._split.set_content(self._content)
        self.set_content(self._split)
        self._breakpoints()

    def _layouts(self) -> None:
        """The same page and preview, side by side or one above the other."""
        views = Adw.MultiLayoutView(vexpand=True)
        side = Gtk.Box(homogeneous=True)  # so that the preview stays where it is, whatever page is shown
        page = Adw.LayoutSlot.new("page")
        page.set_size_request(340, -1)
        side.append(page)
        beside = Adw.LayoutSlot.new("preview")
        beside.set_size_request(330, -1)
        side.append(beside)
        views.add_layout(Adw.Layout(name="beside", content=side))
        tall = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._fold = Gtk.Revealer(child=Adw.LayoutSlot.new("preview"), reveal_child=True, height_request=0)
        tall.append(self._fold)
        tall.append(Adw.LayoutSlot.new("page"))
        views.add_layout(Adw.Layout(name="above", content=tall))
        views.set_child("page", self._stack)
        views.set_child("preview", self._preview_frame)
        self._views = views

    def _header(self) -> Adw.HeaderBar:
        header = Adw.HeaderBar(show_back_button=False)  # an arrow alone does not say that there are more pages, and niri opens
        # windows at half the screen, where the list of them has no room
        self._to_pages = dialogs.button("Pages", "go-previous-symbolic", "Colours, hotkeys, backups and all others (Alt+←)",
                                        lambda: self._split.set_show_content(False), "flat")
        self._to_pages.set_visible(False)
        header.pack_start(self._to_pages)
        self._title = Adw.WindowTitle(title="")
        header.set_title_widget(self._title)
        self._undo = dialogs.button("", "edit-undo-symbolic", "Undo", self.editor.undo)
        self._redo = dialogs.button("", "edit-redo-symbolic", "Redo", self.editor.redo)
        header.pack_start(self._undo)
        header.pack_start(self._redo)
        menu = Gio.Menu()
        first = Gio.Menu()
        first.append("Save", "win.save")
        first.append("Save as new theme…", "win.save-as")
        first.append("Drop unsaved edits", "win.revert")
        menu.append_section(None, first)
        second = Gio.Menu()
        second.append("Take back the last change to my desktop", "win.undo-apply")
        second.append("Show the preview", "win.preview")
        menu.append_section(None, second)
        third = Gio.Menu()
        if SHORTCUTS:
            third.append("Keyboard shortcuts", "win.shortcuts")
        third.append("About Onigiri", "win.about")
        menu.append_section(None, third)
        more = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu", primary=True)
        dialogs.spoken(more, "Menu")
        header.pack_end(more)
        self._apply = dialogs.button("Review and apply", "", "See what would change on your desktop (Ctrl+Enter)", self.review,
                                     "suggested-action")
        header.pack_end(self._apply)
        return header

    def _sidebar(self) -> Gtk.Widget:
        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self._list.add_css_class("navigation-sidebar")
        self._list.update_property([Gtk.AccessibleProperty.LABEL], ["Pages"])
        if self._list.find_property("tab-behavior"):  # since GTK 4.18: arrows go through the list, Tab leads out of it
            self._list.set_tab_behavior(Gtk.ListTabBehavior.ITEM)
        self._lines: dict[str, Gtk.ListBoxRow] = {}
        for entry in PAGES:
            box = Gtk.Box(spacing=12, margin_top=2, margin_bottom=2)
            box.append(Gtk.Image(icon_name=entry.icon))
            box.append(dialogs.label(entry.title, wrap=False))
            line = Gtk.ListBoxRow(child=box)
            line.entry = entry
            line.update_property([Gtk.AccessibleProperty.LABEL], [entry.title])
            self._lines[entry.id] = line
            self._list.append(line)
        self._list.set_header_func(self._line_between)
        self._list.connect("row-activated", lambda _, line: self.go(line.entry.id))
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self._list, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        return view

    @staticmethod
    def _line_between(line: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        new_part = before is not None and before.entry.part != line.entry.part
        line.set_header(Gtk.Separator() if new_part else None)

    def _breakpoints(self) -> None:
        self._points: list[tuple[int, Adw.Breakpoint]] = []

        def at_most(width: int, setters: Sequence[tuple[Any, str, Any]]) -> None:
            point = Adw.Breakpoint.new(self._narrower(width))
            for target, name, value in setters:
                point.add_setter(target, name, value)
            self.add_breakpoint(point)
            self._points.append((width, point))

        narrow = [(self._split, "collapsed", True), (self._to_pages, "visible", True)]
        at_most(WIDE, narrow[:])
        narrow += [(self._views, "layout-name", "above"), (self._apply, "visible", False),
                   (self._view, "reveal-bottom-bars", True)]
        at_most(SIDE_BY_SIDE, narrow)
        at_most(460, [*narrow, (self._to_pages.get_child(), "label", "")])
        self._views.connect("notify::layout-name", lambda *_: self._layout_changed())
        self._layout_changed()
        self.get_settings().connect_object("notify::gtk-font-name", lambda *_: self._letters_changed(), self)

    def _narrower(self, width: int) -> Adw.BreakpointCondition:
        """Than this many pixels at 11 points. Larger letters need more room for the same words."""
        font = Pango.FontDescription.from_string(self.get_settings().get_property("gtk-font-name") or "")
        width = round(width * max(1, font.get_size() / Pango.SCALE / 11))
        return Adw.BreakpointCondition.new_length(Adw.BreakpointConditionLengthType.MAX_WIDTH, width - 1, Adw.LengthUnit.SP)

    def _letters_changed(self) -> None:
        """A theme can change the font of all windows while this one is open."""
        for width, point in self._points:
            point.set_condition(self._narrower(width))

    def _layout_changed(self) -> None:
        above = self._views.get_layout_name() == "above"
        self.preview.set_size_request(-1, 196 if above else -1)
        self.preview.set_vexpand(not above)
        (self._preview_frame.add_css_class if above else self._preview_frame.remove_css_class)("above")

    # ---- keyboard and menu
    def _actions(self, app: Adw.Application) -> None:
        shortcuts = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.BUBBLE)  # a text field gets its Ctrl+Z first
        for name, run, trigger in (
                ("save", self.save, "<Control>s"), ("undo", self.editor.undo, "<Control>z"),
                ("redo", self.editor.redo, "<Control><Shift>z"), ("review", self.review, "<Control>Return|<Control>KP_Enter"),
                ("search", self.search, "<Control>f"), ("save-as", self.save_as, "<Control><Shift>s"),
                ("revert", self.revert, ""), ("undo-apply", self.undo_apply, ""),
                *([("shortcuts", self._shortcuts, "<Control>question")] if SHORTCUTS else []), ("about", self._about, ""),
                ("close", self.close, "<Control>w|<Control>q")):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", self._act, name, run)
            self.add_action(action)
            if trigger:
                shortcuts.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                                                    action=Gtk.NamedAction.new(f"win.{name}")))
        shown = Gio.SimpleAction.new_stateful("preview", None, GLib.Variant.new_boolean(True))
        shown.connect("activate", self._fold_preview)
        self.add_action(shown)
        shortcuts.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("F9"),
                                            action=Gtk.NamedAction.new("win.preview")))
        self.add_controller(shortcuts)

    def _act(self, _: Gio.SimpleAction, __: Any, name: str, run: Callable[[], Any]) -> None:
        """Shortcuts also arrive while a dialog is open. What is behind it must not change then."""
        if name == "close" or not self.get_visible_dialog():
            run()

    def _fold_preview(self, action: Gio.SimpleAction, _: Any) -> None:
        on = not action.get_state().get_boolean()
        action.set_state(GLib.Variant.new_boolean(on))
        self._fold.set_reveal_child(on)
        self._preview_frame.set_visible(on)

    def _shortcuts(self) -> None:
        dialog = Adw.ShortcutsDialog()
        for title, items in (("Theme", (("Save", "<Control>s"), ("Save as new theme", "<Control><Shift>s"),
                                        ("Undo", "<Control>z"), ("Redo", "<Control><Shift>z"))),
                             ("Desktop", (("Review and apply", "<Control>Return"),)),
                             ("Window", (("Search the hotkeys", "<Control>f"), ("Show or hide the preview", "F9"),
                                         ("Keyboard shortcuts", "<Control>question"), ("Close", "<Control>w")))):
            section = Adw.ShortcutsSection(title=title)
            for words, keys_ in items:
                section.add(Adw.ShortcutsItem(title=words, accelerator=keys_))
            dialog.add(section)
        dialog.present(self)

    def _about(self) -> None:
        Adw.AboutDialog(application_name="Onigiri", application_icon="io.github.guy5116.onigiri", version=__version__,
                        website="https://github.com/guy5116/Onigiri", issue_url="https://github.com/guy5116/Onigiri/issues",
                        license_type=Gtk.License.MIT_X11, developer_name="The Onigiri authors",
                        comments="One theme for your whole niri desktop.").present(self)

    # ---- pages
    def go(self, name: str) -> None:
        """Show a page. It is built the first time it is needed."""
        entry = find(name)
        if self._page and self._page.id == entry.id:
            self._show_page()
            return
        page = self._pages.get(entry.id) or self._make(entry)
        if self._page:
            self._page.hidden()
        self._page = page
        self._stack.set_visible_child(page.widget)
        self._content.set_title(entry.title)
        self._list.select_row(self._lines[entry.id])
        self._show_page()
        self.preview.set_content(page.content)
        if entry.id in self._stale:
            self._stale.discard(entry.id)
            page.refresh()
        if entry.id in self._unread:
            self._unread.discard(entry.id)
            page.disk_changed()
        page.shown()

    def _show_page(self) -> None:
        """Away from the list of pages, if that covers the window. The focus then goes to where it was before, which may be on
        another page: out of sight, and the window would hear no key any more."""
        self._split.set_show_content(True)
        focus = self.get_focus()
        if focus and not focus.get_mapped() and not self._page.widget.child_focus(Gtk.DirectionType.TAB_FORWARD):
            self.set_focus(None)

    def _make(self, entry: Entry) -> Any:
        page = entry.load()(self)
        page.id = entry.id
        page.widget = page.build()
        self._pages[entry.id] = page
        self._stack.add_child(page.widget)
        page.refresh()
        return page

    @property
    def page(self) -> Any:
        return self._page

    def search(self) -> None:
        """Ctrl+F: the hotkeys, the longest list there is."""
        self.go("keys")
        self._page.search()

    # ---- keeping everything in step
    def _edited(self) -> None:
        editor = self.editor
        self.preview.show(editor.theme, self.desk, editor.difference())
        self._loader.update(editor.snapshot(), self.desk)
        self._undo.set_sensitive(editor.can_undo)
        self._redo.set_sensitive(editor.can_redo)
        self._undo.set_tooltip_text(f"Undo: {editor.undo_label} (Ctrl+Z)" if editor.can_undo else "Nothing to undo")
        self._redo.set_tooltip_text(f"Redo: {editor.redo_label} (Ctrl+Shift+Z)" if editor.can_redo else "Nothing to redo")
        for name in ("save", "revert"):
            self.lookup_action(name).set_enabled(editor.dirty)
        self._show_title()
        self._stale |= set(self._pages)
        if self._page:
            self._stale.discard(self._page.id)
            self._page.refresh()

    def _show_title(self) -> None:
        editor = self.editor
        self._title.set_title(dialogs.clean(editor.theme.name, 80))
        self._title.set_subtitle("Not saved yet" if editor.dirty else "In use" if self.in_use else "Not in use yet")

    @property
    def in_use(self) -> bool:
        """Is what the editor shows on the desktop? Edits that were saved but not applied do not count."""
        return self.was_applied(self.editor.theme)

    def was_applied(self, theme: Theme) -> bool:
        """Not only a theme of this name. After a backup was restored, nobody knows more than that."""
        return theme.slug == self.current and self._applied in ("", theme.look)

    def read_state(self) -> None:
        state = self.engine.state()
        last = state["history"][-1] if state["history"] else {}
        self.current, self._applied = state["theme"], "undone in part" if last.get("waiting") else state["look"]
        self.last_change = last.get("backup", "")
        self.lookup_action("undo-apply").set_enabled(bool(last))
        self._show_title()
        if self.danger:
            self._warn(self.danger, "Show", lambda: self.go("boot"))
        elif not self.jobs.changing and self.engine.interrupted() and self.engine.cut_off():
            self._warn("The last change was cut off half way.", "Put things back", self.recover)
        elif self.engine.damaged():
            self._warn("Onigiri's own notes are damaged, so undo is not possible. Your backups are fine.", "Backups",
                       lambda: self.go("backups"))
        elif self.editor.changed_elsewhere:
            self._warn("This theme was changed by another program.", "Load it again", self.reload)
        else:
            self._banner.set_revealed(False)

    def set_danger(self, text: str) -> None:
        """Something about booting is not in order. It is said on every page, until it is solved."""
        self.danger, self._told_danger = text, False
        self.read_state()

    def _warn(self, text: str, words: str, action: Callable[[], Any]) -> None:
        self._banner.set_title(text)
        self._banner.set_button_label(words)
        self._banner_action = action
        self._banner.set_revealed(True)

    def _looked_around(self, found: dict[str, Any]) -> None:
        self.yours, self.desk = found, desk.USUAL | found
        self._edited()

    def _busy_changed(self) -> None:
        busy = bool(self.jobs.changing)
        for widget in (self._apply, self._low):
            widget.set_sensitive(not busy)
        self.lookup_action("undo-apply").set_enabled(not busy and bool(self.last_change))
        if self._page:
            self._page.busy(busy)
        if not busy:
            self._touched()  # nobody looked at the disk meanwhile

    def _progressed(self, text: str) -> bool:
        self.on_progress(text)
        return False

    # ---- somebody else changes files: the command line, an editor
    def _watch(self) -> None:
        """Called again whenever one of these folders may have come into being, or another theme was opened."""
        ctx = self.ctx
        wanted = (ctx.own_state, ctx.own_config, ctx.user_themes, ctx.user_themes / self.editor.theme.slug)
        folders = [folder for folder in wanted if folder.is_dir()]
        if folders == list(self._monitors):
            return
        for monitor in self._monitors.values():
            monitor.cancel()
        self._monitors = {}
        for folder in folders:
            monitor = Gio.File.new_for_path(str(folder)).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            monitor.connect("changed", self._touched)
            self._monitors[folder] = monitor

    def _touched(self, *_: Any) -> None:
        if not self._look_later:
            self._look_later = GLib.timeout_add(300, self._look_now)

    def _look_now(self) -> bool:
        self._look_later = 0
        if not self._closing:
            self.look_at_disk()
        return False

    def look_at_disk(self) -> None:
        """Without edits of your own, a changed theme is simply loaded again. With some, you are asked."""
        if self.jobs.changing:
            return
        self._watch()
        try:
            if self.editor.changed_elsewhere and not self.editor.dirty:
                self.editor.open(self.editor.theme.slug)
                self.toast("The theme was changed by another program. This is the new version.")
        except OnigiriError:
            pass  # half written, or gone; the banner says so and there is another look soon
        self.read_state()
        self._disk_changed()

    def _disk_changed(self) -> None:
        """The page in sight looks again now, the others when they are shown."""
        self._unread |= set(self._pages)
        if self._page:
            self._unread.discard(self._page.id)
            self._page.disk_changed()

    # ---- telling
    def toast(self, text: str, words: str = "", action: Callable[[], Any] | None = None, seconds: int = 5) -> Adw.Toast:
        made = Adw.Toast(title=dialogs.clean(text), use_markup=False, timeout=seconds)
        if words and action:
            made.set_button_label(words)
            made.connect("button-clicked", lambda _: action())
        self.toasts.dismiss_all()  # "Undone" must not wait until "Applied" has had its time
        self.toasts.add_toast(made)
        return made

    def tell_all(self, heading: str, messages: Sequence[str]) -> None:
        """Things worth knowing after a change. Several wait folded up, so that the result stays in sight."""
        if not messages:
            self._told.set_reveal_child(False)
            return
        self._wants_to_close = False  # they have to be read first
        first, *more = map(dialogs.sentence, messages)
        if more:
            made = dialogs.fold(heading, first, subtitle_lines=1)
            for text in (first, *more):
                line = dialogs.row(text)
                line.set_title_lines(0)
                line.set_title_selectable(True)
                made.add_row(line)
        else:
            made = dialogs.row(heading, first)
            made.set_subtitle_selectable(True)
        made.add_suffix(dialogs.button("", "window-close-symbolic", "Close", lambda: self._told.set_reveal_child(False), "flat",
                                       "circular"))
        group = dialogs.group("", "", made)
        for side in ("start", "end", "top", "bottom"):
            group.set_property(f"margin-{side}", 10)
        self._told.set_child(Gtk.ScrolledWindow(child=group, propagate_natural_height=True, max_content_height=260,
                                                hscrollbar_policy=Gtk.PolicyType.NEVER))
        self._told.set_reveal_child(True)

    def tell_outcome(self, outcome: Outcome, again: str = "", heading: str = "Not finished") -> None:
        """What is worth knowing after a change. First what could not be put back yet. again: how to go on with that here."""
        if outcome.left:
            self.tell_all(heading, [*outcome.left, *filter(None, [again]), *outcome.messages])
        else:
            self.tell_all("Good to know", outcome.messages)

    def show_error(self, error: BaseException, heading: str = "That did not work") -> None:
        """One dialog at a time for mistakes of ours: one while drawing would otherwise open sixty a second."""
        if self._closing:
            return
        if isinstance(error, (OnigiriError, OSError)):
            dialogs.tell_error(self, error, heading)
        elif not self._confessing:
            self._confessing = True
            dialogs.tell_error(self, error, heading).connect("closed", lambda _: setattr(self, "_confessing", False))

    def attempt(self, work: Callable[[], Any], heading: str = "That did not work") -> bool:
        """Run something quick. Problems are shown, whatever they are."""
        try:
            work()
        except Exception as error:
            self.show_error(error, heading)
            return False
        return True

    # ---- the theme that is open
    def open_theme(self, slug: str, then: Callable[[], Any] | None = None) -> None:
        """Asks first if there are edits that would be lost."""

        def switch() -> None:
            if self.attempt(lambda: self.editor.open(slug), "This theme cannot be opened"):
                self._watch()
                self.read_state()
                if then:
                    then()

        self.settle(switch)

    def settle(self, then: Callable[[], Any], *, question: str = "Save your edits first?") -> None:
        """Go on once the unsaved edits are saved or given up. Cancel means: do not go on."""
        if not self.editor.dirty:
            then()
            return

        def answered(answer: str) -> None:
            if answer == "discard":
                self.editor.drop()
                then()
            elif answer == "save":
                self.save(then)

        name = dialogs.clean(self.editor.theme.name, 60)
        dialogs.ask(self, question, f"You have changed {name} and not saved it yet.",
                    [("discard", "Do not save", "destructive"), ("save", "Save", "suggested")], answered)

    def save(self, then: Callable[[], Any] | None = None) -> None:
        editor = self.editor
        if not editor.dirty:
            if then:
                then()
            return
        copied = editor.saved.builtin

        def store(overwrite: bool) -> None:
            editor.save(overwrite=overwrite)
            self._watch()
            self.read_state()
            self._disk_changed()
            if then:
                then()
            else:
                self.toast(f"Saved as your own copy of {editor.theme.name}. The original stays." if copied else "Saved.")

        try:
            store(False)
        except ConflictError as error:
            dialogs.ask(self, "This theme was changed by another program", dialogs.sentence(error.hint),
                        [("load", "Load it again", ""), ("mine", "Overwrite with mine", "destructive")],
                        lambda answer: self.reload() if answer == "load" else self.attempt(lambda: store(True)))
        except (OnigiriError, OSError) as error:
            self.show_error(error, "The theme was not saved")

    def save_as(self) -> None:
        """What is in the editor becomes a new theme; the old one stays as it is on disk."""
        self.ask_name("Save as new theme", f"{self.editor.theme.name} 2", "Save", self._create)

    def _create(self, name: str) -> None:
        made = self.editor.library.create(name, self.editor.snapshot())
        self.editor.open(made.slug)
        self._watch()
        self.read_state()
        self.toast(f"Saved as {made.name}.")

    def ask_name(self, heading: str, start: str, words: str, done: Callable[[str], Any], body: str = "") -> None:
        """Ask for a name until it is one that works. What is wrong with it is said right below the field."""
        entry = Adw.EntryRow(title="Name", text=start, max_length=60)
        wrong = dialogs.label("", "error", "caption")
        wrong.set_visible(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        rows.append(entry)
        box.append(rows)
        box.append(wrong)
        dialog = Adw.AlertDialog(heading=heading, body=body, body_use_markup=False, extra_child=box, close_response="cancel")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", words)
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")
        entry.connect("entry-activated", lambda _: dialog.set_close_response("ok") or dialog.close())

        def check(*_: Any) -> None:
            dialog.set_response_enabled("ok", bool(entry.get_text().strip()))

        def answered(_: Any, answer: str) -> None:
            if answer != "ok" or not entry.get_text().strip():
                return
            try:
                done(entry.get_text().strip())
            except OnigiriError as error:  # ask again, with the reason
                self.ask_name(heading, entry.get_text(), words, done, dialogs.sentence(f"{error.message}. {error.hint}"))

        entry.connect("changed", check)
        dialog.connect("response", answered)
        dialog.present(self)
        entry.grab_focus()

    def revert(self) -> None:
        dialogs.ask(self, "Drop your unsaved edits?", "The theme goes back to how it was last saved.",
                    [("drop", "Drop them", "destructive")], lambda _: self.reload())

    def reload(self) -> None:
        self.attempt(lambda: self.editor.open(self.editor.theme.slug), "This theme cannot be opened")
        self.read_state()

    # ---- changing something
    def change(self, what: str, work: Callable[[], Any], done: Done, failed: Failed | None = None) -> bool:
        """In the background, one at a time. Somebody who asks for a second one meanwhile is told that nothing happened."""
        if self.jobs.change(what, work, done, failed):
            return True
        dialogs.tell(self, "One thing at a time", f"{self.jobs.changing} is not done yet. Try again in a moment.")
        return False

    def review(self, theme: Theme | None = None, only: Sequence[str] | None = None) -> None:
        """Look at what would change. With a theme, that one is reviewed instead of what is in the editor."""
        if self.jobs.changing or self.get_visible_dialog():
            return
        from onigiri.gui.review import Review

        Review(self, theme, only).present(self)

    def changed_desktop(self, words: str, outcome: Outcome, again: str = "") -> None:
        """After apply, restore or eject: say so, and offer the way back."""
        self.read_state()
        words = "Not everything could be put back yet." if outcome.left else words
        if outcome.backup:
            self.toast(words, "Undo", lambda: self.undo_apply(outcome.backup), 12)
        else:
            self.toast(words)
        self.tell_outcome(outcome, again)
        self.after_change()

    def after_change(self) -> None:
        self._watch()  # the first change makes folders that were not there to be watched
        self.jobs.look("desk", lambda: desk.look_around(self.ctx), self._looked_around, lambda error: None)
        self._stale |= set(self._pages)
        self._disk_changed()

    def undo_apply(self, expected: str = "", force: bool | None = None) -> None:
        """Take back the last change of the desktop. expected: the backup of the change the button was offered for.

        force: also what was edited since, and without what cannot be put back. None: not decided yet, so ask if it matters.
        """
        history = self.engine.state()["history"]
        last = history[-1] if history else {}
        if expected and last.get("backup") != expected:
            self.toast("Something else was changed since then. See Backups for the way back.", "Backups",
                       lambda: self.go("backups"))
            return
        if force is None and last.get("waiting"):
            dialogs.ask(self, "Go on undoing?", "Not everything could be put back the last time. If that is solved now, try "
                        "again. Or leave the rest as it is.",
                        [("leave", "Leave the rest", "destructive"), ("again", "Try again", "suggested")],
                        lambda answer: self.undo_apply(expected, answer == "leave"))
            return

        def failed(error: BaseException) -> None:
            self.read_state()
            if isinstance(error, (BackupError, ConflictError)) and not force and "--force" in error.hint:
                more = ("Undoing puts them back to how they were before the change. What they are now is kept in an automatic "
                        "backup." if isinstance(error, ConflictError) else "What is damaged stays as it is now.")
                dialogs.ask(self, "Undo anyway?", f"{dialogs.sentence(error.message)} {more}",
                            [("force", "Undo anyway", "destructive")], lambda _: self.undo_apply(expected, True))
            else:
                self.show_error(error, "Nothing was undone")

        def done(outcome: Outcome) -> None:
            self.read_state()
            kept = self.last_change == last.get("backup")  # still on the list of what can be undone
            if outcome.left and not kept:
                self.toast("The rest stays as it is now.")
                self.tell_outcome(outcome, "“Remove…” on the page Backups takes out what is left of Onigiri", "Left as it is")
            elif outcome.left:
                self.toast("Not everything could be undone yet.")
                self.tell_outcome(outcome, "When that is solved, press “Take it back” on the page Backups")
            else:
                self.toast("An earlier change was cut off. It was put back." if kept else
                           "Undone." if outcome.files or outcome.settings else "There was nothing to put back.")
                self.tell_outcome(outcome)
            self.after_change()

        self.change("Undoing the last change", lambda: self.engine.undo(force=bool(force)), done, failed)

    def recover(self) -> None:
        def work() -> str:
            with self.engine.lock():
                return self.engine.recover()

        def done(text: str) -> None:
            self.read_state()
            self.tell_all("Everything is put back", [text or "Nothing was cut off. All is well."])
            self.after_change()

        self.change("Putting things back", work, done)

    # ---- hotkeys belong to you, not to a theme, so several pages may ask to apply them
    def apply_keys(self) -> None:
        """Only niri, and only the theme that is in use, so that no unsaved edit slips in."""
        if not self.current:
            name = dialogs.clean(self.editor.theme.name, 40)
            dialogs.ask(self, "Hotkeys come with a theme",
                        f"No theme is in use yet. You can apply {name} everywhere, or only in niri: that is your hotkeys, and "
                        "how windows look.", [("niri", "Only niri", ""), ("review", f"Review {name}", "suggested")],
                        lambda answer: self.review(only=["niri"] if answer == "niri" else None))
            return
        self.attempt(lambda: self.review(self.editor.library.load(self.current), ["niri"]))

    def open_guide(self, local: Path | None, address: str) -> None:
        """The rescue guide, readable right here and with its address for the phone."""
        text = local.read_text("utf-8", "replace") if local else "It is on the web, at the address above."
        view = Gtk.TextView(buffer=Gtk.TextBuffer(text=text), editable=False, cursor_visible=False,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            left_margin=16, right_margin=16, top_margin=8, bottom_margin=16, pixels_below_lines=3)
        view.update_property([Gtk.AccessibleProperty.LABEL], ["Rescue guide"])
        web = dialogs.button("Open in the browser", "", "", lambda: Gtk.UriLauncher(uri=address).launch(self, None, None))
        top = dialogs.group("", "", dialogs.row("For your phone", address, web))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(Adw.Clamp(child=top, maximum_size=640, margin_start=14, margin_end=14))
        box.append(Gtk.ScrolledWindow(child=view, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        bars = Adw.ToolbarView(content=box)
        bars.add_top_bar(Adw.HeaderBar())
        Adw.Dialog(title="Rescue guide", content_width=640, content_height=700, child=bars).present(self)

    # ---- closing
    def _close(self, _: Any) -> bool:
        if self.jobs.changing:
            self.toast(f"{self.jobs.changing}. The window closes when it is done.")
            self._close_when_done()
            return True
        if self.editor.dirty:
            self.settle(self.close)
            return True
        if self.danger and not self._told_danger:
            def answered(_: str) -> None:
                self._told_danger = True
                self.close()

            dialogs.ask(self, self.danger,
                        "The page Boot says what is wrong and how to solve it. That page is gone when you close.",
                        [("close", "Close anyway", "destructive")], answered)
            return True
        self._closing = True
        if self._look_later:
            GLib.source_remove(self._look_later)
            self._look_later = 0
        if self._page:
            self._page.hidden()
        return False

    def _close_when_done(self) -> None:
        if self._wants_to_close:
            return
        self._wants_to_close = True

        def look() -> bool:
            if self.jobs.changing:
                return True
            wanted, self._wants_to_close = self._wants_to_close, False
            if wanted and not self.get_visible_dialog():  # it says how this ended, and has to be read first
                self.close()
            return False

        GLib.timeout_add(200, look)
