"""Hotkeys: every one that works, who set it, and a dialog to change it.

Yours are saved at once, for all themes. niri gets them when they are applied, which the page offers as long as it is due.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from gi.repository import Adw, Gdk, GLib, Gtk

from onigiri import keys
from onigiri.errors import OnigiriError, ThemeError
from onigiri.gui import dialogs, hotkeys
from onigiri.gui.pages.base import Page
from onigiri.gui.rows import Picker
from onigiri.keys import Bind

CAPTURE_SECONDS = 12


def caps(combo: str, mod: str) -> Gtk.Widget:
    """The keys of a combination, drawn as keys."""
    box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
    for text in hotkeys.caps(combo, mod):
        box.append(dialogs.label(dialogs.clean(text, 30), "key", wrap=False))
    box.update_property([Gtk.AccessibleProperty.LABEL], [" + ".join(hotkeys.caps(combo, mod))])
    return box


class PAGE(Page):
    title = "Hotkeys"
    intro = ("Everything your keys do in niri. The ones you change here are yours: they win over every theme and over your niri "
             "config.")

    def groups(self) -> Iterable[Gtk.Widget]:
        self.found = hotkeys.Hotkeys([], [], "Super", frozenset(), False)
        self._theme_binds: Any = object()
        self._search = Gtk.SearchEntry(placeholder_text="Search by key or by what it does", hexpand=True)
        self._search.connect("search-changed", lambda _: self._filter())
        self._search.connect("stop-search", lambda entry: entry.set_text(""))
        tools = Gtk.Box(spacing=8)
        tools.append(self._search)
        tools.append(dialogs.button("New", "list-add-symbolic", "New hotkey", lambda: self.edit(None)))
        self._apply = dialogs.button("Apply hotkeys", "", "", self.window.apply_keys, "suggested-action")
        self._due = dialogs.group("", "", dialogs.row("Not in use yet", "niri gets your hotkeys when you apply them",
                                                      self._apply))
        self._due.set_visible(False)
        self._worth = Adw.Bin(visible=False)
        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self._none = dialogs.label("No hotkey matches your search.", "dim-label", xalign=0.5)
        self._none.set_visible(False)
        self._parts: list[tuple[Gtk.Widget, list[tuple[Gtk.Widget, Bind]]]] = []
        return tools, self._due, self._worth, self._list, self._none

    def search(self) -> None:
        self._search.grab_focus()

    # ---- the list
    def refresh(self) -> None:
        binds = self.editor.theme.values.get("keys.binds"), self.editor.theme.slug
        if binds != self._theme_binds:
            self._theme_binds = binds
            self.load()

    def disk_changed(self) -> None:
        self.load()

    def busy(self, busy: bool) -> None:
        self._apply.set_sensitive(not busy)

    def load(self) -> None:
        ctx, shown, slug, library = self.window.ctx, self.editor.snapshot(), self.window.current, self.editor.library

        def work() -> hotkeys.Hotkeys:
            try:
                used = library.load(slug) if slug else None
            except ThemeError:  # deleted or damaged since it was applied; that is no reason to show no hotkeys
                used = None
            return hotkeys.read(ctx, shown, used)

        self.window.jobs.look("hotkeys", work, self._fill, self._failed)

    def _failed(self, error: BaseException) -> None:
        """Most likely a mistake in the niri config or in keys.toml. It stays on the page until that is fixed."""
        if not isinstance(error, OnigiriError):
            self.window.show_error(error)
            return
        self._empty()
        self._list.append(dialogs.group("The hotkeys cannot be read", "", self._words(error.message, error.hint)))

    @staticmethod
    def _words(text: str, more: str = "") -> Gtk.Widget:
        made = dialogs.row(dialogs.sentence(text), more)
        made.set_title_lines(0)
        made.set_subtitle_selectable(True)
        return made

    def _empty(self) -> None:
        while child := self._list.get_first_child():
            self._list.remove(child)
        self._parts = []
        self._none.set_visible(False)

    def _fill(self, found: hotkeys.Hotkeys) -> None:
        if self._parts and found == self.found:  # nothing new since the window had the focus last
            return
        self.found = found
        self._due.set_visible(found.waiting)
        self._worth.set_child(dialogs.group("Worth a look", "", *(self._words(text) for text in found.warnings)))
        self._worth.set_visible(bool(found.warnings))
        self._empty()
        theme = dialogs.clean(self.editor.theme.name, 40)
        for origin, title, words in (("you", "Yours", "For all themes."),
                                     ("theme", f"From {theme}", "Only while this theme is in use."),
                                     ("config", "From your niri config", "Your config file stays as it is when you change one.")):
            binds = [bind for bind in found.binds if bind.origin == origin]
            if binds:
                rows = [self._row(bind) for bind in binds]
                group = dialogs.group(title, words, *rows)
                self._parts.append((group, list(zip(rows, binds, strict=True))))
                self._list.append(group)
        self._filter()

    def _row(self, bind: Bind) -> Gtk.Widget:
        does = keys.describe(bind.action)
        words = [does] if does != bind.title else []
        if bind.replaces:
            words.append(f"Instead of: {keys.describe(bind.replaces)}")
        made = dialogs.row(bind.title or does, ". ".join(words), caps(bind.combo, self.found.mod), lines=2)
        made.set_title_lines(2)
        made.set_activatable(True)
        made.connect("activated", lambda _: self.edit(bind))
        if bind.source:
            made.set_tooltip_text(bind.source)
        return made

    def _filter(self) -> None:
        text = self._search.get_text()
        left = 0
        for group, rows in self._parts:
            shown = 0
            for row, bind in rows:
                fits = hotkeys.matches(bind, text, self.found.mod)
                row.set_visible(fits)
                shown += fits
            group.set_visible(shown > 0)
            left += shown
        self._none.set_visible(bool(self._parts) and not left)

    # ---- changing
    def edit(self, bind: Bind | None) -> KeyDialog:
        return KeyDialog(self, bind)

    def change(self, wanted: dict[str, str | None], words: str) -> None:
        """Save some of yours, and offer the way back."""
        ctx = self.window.ctx
        back = hotkeys.change(ctx, wanted)

        def undo() -> None:
            if self.window.attempt(lambda: hotkeys.change(ctx, back)):
                self.load()

        self.window.toast(words, "Undo", undo, 8)
        self.load()

    def moved(self, wanted: dict[str, str | None], words: str) -> None:
        """One of yours is part of the open theme now. The way back undoes both, or it would be lost with unsaved edits."""
        ctx, editor = self.window.ctx, self.editor
        back, after = hotkeys.change(ctx, wanted), editor.theme

        def undo() -> None:
            if self.window.attempt(lambda: hotkeys.change(ctx, back)):
                if editor.theme is after:
                    editor.undo()
                self.load()

        self.window.toast(f"{words}. Save the theme to keep it.", "Undo", undo, 12)
        self.load()

    # ---- for dev/gui-shot
    def shoot_new(self) -> None:
        dialog = self.edit(None)
        dialog.typed.set_text("Mod+Return")
        dialog.command.set_text("kitty --hold")

    def shoot_edit(self) -> None:
        self.edit(next(bind for bind in self.found.binds if bind.action.startswith("focus-workspace ")))


PROGRAM, NIRI, NOTHING, RAW = range(4)
MODIFIERS = (("Super", Gdk.ModifierType.SUPER_MASK), ("Ctrl", Gdk.ModifierType.CONTROL_MASK),
             ("Alt", Gdk.ModifierType.ALT_MASK), ("Shift", Gdk.ModifierType.SHIFT_MASK))


class KeyDialog(Adw.Dialog):
    """One hotkey: which keys, and what they do."""

    __gtype_name__ = "OnigiriKeyDialog"

    def __init__(self, page: PAGE, bind: Bind | None):
        super().__init__(title="Change hotkey" if bind else "New hotkey", content_width=480, content_height=600)
        self.page, self.window, self.bind, self.mod = page, page.window, bind, page.found.mod
        self.combo = bind.combo if bind else ""
        self.action_name = ""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=14, margin_end=14, margin_top=4,
                      margin_bottom=14)
        for part in (self._keys_part(), self._does_part(), self._where_part()):
            box.append(part)
        self._fill(bind.action if bind else "")
        self.button = dialogs.button("Save", "", "", self.save, "suggested-action", "pill")
        self.button.set_halign(Gtk.Align.CENTER)
        self._way_back = dialogs.button("", "", "", self.go_back, "pill")
        self._way_back.set_visible(bool(bind) and bind.origin != "config")
        if bind and bind.origin == "you":
            self._way_back.set_label("Back to the original" if self._known(bind.combo) else "Delete")
        elif bind:
            self._way_back.set_label("Take it out of the theme")
        bottom = Adw.WrapBox(child_spacing=8, line_spacing=8, halign=Gtk.Align.CENTER, margin_top=8, margin_bottom=12)
        bottom.append(self._way_back)
        bottom.append(self.button)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        view.add_bottom_bar(bottom)
        self.set_child(view)
        self.connect("closed", lambda _: self.stop_capture())
        dialogs.let_go(self, self.window.jobs)
        self.check()
        self.present(self.window)

    def _known(self, combo: str) -> bool:
        return keys.normalize_combo(combo, self.mod) in self.page.found.below

    # ---- which keys
    def _keys_part(self) -> Gtk.Widget:
        self._capturing = 0
        self._held = Adw.Bin(halign=Gtk.Align.CENTER)
        self._hint = dialogs.label("", "dim-label", "caption", xalign=0.5)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inner.append(self._held)
        inner.append(self._hint)
        self.capture = Gtk.Button(child=inner)
        self.capture.add_css_class("capture")
        self.capture.add_css_class("flat")
        self.capture.connect("clicked", lambda _: self.start_capture())
        listener = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        listener.connect("key-pressed", self._pressed)
        self.capture.add_controller(listener)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda _: self.stop_capture())
        self.capture.add_controller(focus)
        self.typed = Adw.EntryRow(title="Or type them, like Mod+Shift+T", text=self.combo, max_length=80)
        self.typed.connect("changed", lambda _: self.check())
        self.typed.connect("entry-activated", lambda _: self.save())
        self._note = dialogs.label("", "caption")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(self.capture)
        box.append(dialogs.group("", "", self.typed))
        box.append(self._note)
        return box

    def start_capture(self) -> None:
        """niri lets a window have all keys for a while, if it asks. Some hotkeys are never given away; those can be typed."""
        if self._capturing:
            return
        self.capture.grab_focus()
        self._capturing = GLib.timeout_add_seconds(CAPTURE_SECONDS, self._timed_out)
        surface = self.window.get_surface()
        if surface:
            surface.inhibit_system_shortcuts(None)
        self._held.set_child(dialogs.label("Press the keys now", "heading"))
        self._hint.set_label("Esc stops. If something else happens, niri keeps these keys for itself: type them below.")

    def _timed_out(self) -> bool:
        self._capturing = 0
        self._give_back()
        return False

    def stop_capture(self) -> None:
        if self._capturing:
            GLib.source_remove(self._capturing)
            self._capturing = 0
            self._give_back()

    def _give_back(self) -> None:
        surface = self.window.get_surface()
        if surface:
            surface.restore_system_shortcuts()
        self.check()

    def _pressed(self, controller: Gtk.EventControllerKey, value: int, code: int, state: Gdk.ModifierType) -> bool:
        if not self._capturing:
            return False
        held = [name for name, mask in MODIFIERS if state & mask]
        if value == Gdk.KEY_Escape and not held:
            self.stop_capture()
            return True
        event = controller.get_current_event()
        if event and event.is_modifier():
            return True
        found, places, values = self.window.get_display().map_keycode(code)
        symbols = [(place.group, place.level, v, Gdk.keyval_name(v) or "") for place, v in zip(places or (), values or ())]
        combo = hotkeys.pressed(symbols or [(0, 0, value, Gdk.keyval_name(value) or "")], controller.get_group(), held, self.mod)
        if combo:
            self.take(combo)
        return True

    def take(self, combo: str) -> None:
        self.stop_capture()
        self.typed.set_text(combo)

    # ---- what they do
    def _does_part(self) -> Gtk.Widget:
        self.mode = Adw.ComboRow(title="What it does", model=Gtk.StringList.new(
            ["Run a program", "Something in niri", "Nothing", "As written in niri's config"]))
        self.mode.connect("notify::selected", lambda *_: self._mode_changed())
        self.command = Adw.EntryRow(title="Program, like firefox --private-window", max_length=2000)
        self.pick = dialogs.row("Action", "", Gtk.Image(icon_name="go-next-symbolic"))
        self.pick.set_activatable(True)
        self.pick.connect("activated", lambda _: self.choose_action())
        self.argument = Adw.EntryRow(max_length=200)
        self.raw = Adw.EntryRow(title="Action, like focus-workspace 3", max_length=keys.MAX_ACTION)
        for entry in (self.command, self.argument, self.raw):
            entry.connect("changed", lambda _: self.check())
            entry.connect("entry-activated", lambda _: self.save())
        self._wrong = dialogs.label("", "caption")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(dialogs.group("", "", self.mode, self.command, self.pick, self.argument, self.raw))
        box.append(self._wrong)
        return box

    def _fill(self, action: str) -> None:
        """Show an action in the form that suits it best."""
        command, (name, argument) = hotkeys.command_of(action), hotkeys.parts_of(action)
        self.command.set_text(command or "")
        self.raw.set_text(action if action != keys.DISABLED else "")
        if name in keys.ACTIONS and command is None:
            self._chosen(name, argument)
        self.mode.set_selected(PROGRAM if command is not None or not action else NOTHING if action == keys.DISABLED else
                               NIRI if name in keys.ACTIONS else RAW)
        self._mode_changed()

    def _mode_changed(self) -> None:
        mode = self.mode.get_selected()
        kind = keys.ACTIONS[self.action_name].args if self.action_name else ""
        for widget, on in ((self.command, mode == PROGRAM), (self.pick, mode == NIRI),
                           (self.argument, mode == NIRI and bool(kind)), (self.raw, mode == RAW)):
            widget.set_visible(on)
        self.mode.set_subtitle("The key is off. niri still catches it, so apps do not see it either." if mode == NOTHING else "")
        self.check()

    def choose_action(self) -> None:
        names = {hotkeys.label(name): name for name in keys.ACTIONS if name not in ("spawn", "spawn-sh")}
        Picker(self.window, "What it does", lambda ctx: list(names), hotkeys.label(self.action_name) if self.action_name else "",
               lambda label: self._chosen(names[label], ""), kind="plain")

    def _chosen(self, name: str, argument: str) -> None:
        self.action_name = name
        self.pick.set_title(hotkeys.label(name))
        self.pick.set_subtitle(name)
        self.argument.set_title(hotkeys.ARGUMENTS.get(keys.ACTIONS[name].args, ""))
        self.argument.set_text(argument)
        self._mode_changed()

    def action(self) -> str:
        """What was chosen, checked. Raises OnigiriError with the reason if it is not complete."""
        mode, before = self.mode.get_selected(), self.bind.action if self.bind else ""
        if mode == NOTHING:
            return keys.DISABLED
        if mode == RAW:
            return keys.check_action(self.raw.get_text())
        if mode == NIRI:
            if not self.action_name:
                raise OnigiriError("choose an action")
            return hotkeys.niri_action(self.action_name, self.argument.get_text(), before)
        text = self.command.get_text()
        return before if before and hotkeys.command_of(before) == text else hotkeys.action_for(text)

    # ---- for whom
    def _where_part(self) -> Gtk.Widget:
        name = dialogs.clean(self.window.editor.theme.name, 40)
        self.where = Adw.ComboRow(title="For", model=Gtk.StringList.new(["All themes", f"Only {name}"]))
        self.where.set_selected(1 if self.bind and self.bind.origin == "theme" else 0)
        self.where.connect("notify::selected", lambda *_: self.check())
        self.old = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
        self._old_row = dialogs.row("Free the old keys", "", self.old, activate=self.old)
        return dialogs.group("", "", self.where, self._old_row)

    # ---- checking as you type
    def check(self) -> bool:
        """Say what is wrong or worth knowing, right where it is."""
        if not hasattr(self, "button"):
            return False
        text = self.typed.get_text().strip()
        try:
            combo, problem = keys.check_combo(text), ""
        except OnigiriError as error:
            combo, problem = "", dialogs.sentence(f"{error.message}. {error.hint}") if text else ""
        self.combo = combo
        if not self._capturing:
            self._held.set_child(caps(combo, self.mod) if combo else dialogs.label("No keys yet", "heading"))
            self._hint.set_label("Click here to press them")
        self._say(self._note, problem or self._in_use(combo), bool(problem))

        action, problem = "", ""
        try:
            action = self.action()
        except OnigiriError as error:
            untouched = not (self.command.get_text() or self.argument.get_text() or self.raw.get_text())
            problem = "" if untouched else dialogs.sentence(f"{error.message}. {error.hint}")
        program = hotkeys.program_of(action)
        missing = program and not program.startswith("~") and not self.window.ctx.has(program)
        absent = f"{dialogs.clean(program, 60)} is not installed here." if missing else ""
        self._say(self._wrong, problem or absent, bool(problem))
        self._old_row.set_visible(self._moved and self.bind.action != keys.DISABLED)
        if self.bind:
            self._old_row.set_subtitle(f"{' + '.join(hotkeys.caps(self.bind.combo, self.mod))} does nothing then")
        self.button.set_sensitive(bool(combo and action))
        return bool(combo and action)

    @staticmethod
    def _say(label: Gtk.Label, text: str, wrong: bool) -> None:
        label.set_label(text)
        label.set_visible(bool(text))
        for name, on in (("error", wrong), ("warning", not wrong)):
            (label.add_css_class if on else label.remove_css_class)(name)

    @property
    def _moved(self) -> bool:
        return bool(self.bind and self.combo) and not self._same(self.bind.combo)

    def _same(self, combo: str) -> bool:
        return keys.normalize_combo(combo, self.mod) == keys.normalize_combo(self.combo, self.mod)

    def _in_use(self, combo: str) -> str:
        if not combo or self.bind and self._same(self.bind.combo):
            return ""
        other = next((bind for bind in self.page.found.binds if self._same(bind.combo)), None)
        if not other or other.action == keys.DISABLED:
            return ""
        return f"These keys are in use: {dialogs.clean(other.title, 100)}. Saving replaces that."

    # ---- saving
    def save(self) -> None:
        if not self.check():
            return
        combo, action, bind = self.combo, self.action(), self.bind
        theme_only = self.where.get_selected() == 1
        if bind and not self._moved and action == bind.action and theme_only == (bind.origin == "theme"):
            self.close()
            return
        free = self._moved and self.old.get_active()
        words = f"{' + '.join(hotkeys.caps(combo, self.mod))}: {keys.describe(action)}"
        work: Callable[[], None] = (lambda: self._into_theme(combo, action, free, words)) if theme_only else (
            lambda: self._into_yours(combo, action, free, words))
        if self.window.attempt(work, "The hotkey was not saved"):
            self.close()

    def _into_yours(self, combo: str, action: str, free: bool, words: str) -> None:
        wanted: dict[str, str | None] = {combo: action}
        if free and self.bind:
            wanted[self.bind.combo] = keys.DISABLED if self._known(self.bind.combo) else None
        self.page.change(wanted, words)

    def _into_theme(self, combo: str, action: str, free: bool, words: str) -> None:
        """Part of the theme in the editor, so it is saved and undone with the other edits."""
        binds = dict(self.window.editor.get("keys.binds") or {})
        binds = {c: a for c, a in binds.items() if not self._same(c)}
        if free and self.bind:
            old = keys.normalize_combo(self.bind.combo, self.mod)
            binds = {c: a for c, a in binds.items() if keys.normalize_combo(c, self.mod) != old}
            if self.bind.origin == "config" or self.bind.replaces:
                binds[self.bind.combo] = keys.DISABLED
        self.window.editor.set("keys.binds", {**binds, combo: action})
        if self.bind and self.bind.origin == "you" and (free or not self._moved):  # it moves from yours into the theme
            self.page.moved({self.bind.combo: None}, words)
            return
        yours = any(bind.origin == "you" and self._same(bind.combo) for bind in self.page.found.binds)
        self.window.toast(f"{words}. Your own hotkey for these keys still wins." if yours else words)

    def go_back(self) -> None:
        """Forget this override. What was there before works again."""
        bind = self.bind
        assert bind
        words = f"{' + '.join(hotkeys.caps(bind.combo, self.mod))} is back to the original."
        if bind.origin == "you":
            words = words if self._known(bind.combo) else "Hotkey deleted."
            done = self.window.attempt(lambda: self.page.change({bind.combo: None}, words))
        else:
            old = keys.normalize_combo(bind.combo, self.mod)
            theirs = self.window.editor.get("keys.binds") or {}
            binds = {c: a for c, a in theirs.items() if keys.normalize_combo(c, self.mod) != old}
            done = self.window.attempt(lambda: self.window.editor.set_many({"keys.binds": binds or None}))
        if done:
            self.close()
