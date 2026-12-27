"""One kind of row for every setting. A page names the settings; what a row looks like follows from the Field.

A row has three states:
  * the theme says nothing and that means "leave it alone": the row says so and has a button Change
  * the theme says nothing and the value follows from others: it is shown, marked as automatic
  * the theme sets it: there is a button to take that back
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from onigiri.errors import ThemeError
from onigiri.gui import desk, dialogs, xcursor
from onigiri.gui.colorpick import ColorButton
from onigiri.schema import Field
from onigiri.targets import gtk as installed
from onigiri.theme import REQUIRED

if TYPE_CHECKING:
    from onigiri.gui.window import Window

LEFT_ALONE = "Not changed"
# What a setting is part of. As long as that is switched off, it changes nothing, and its row is grey.
NEEDS: tuple[tuple[str, Callable[[Callable[[str], Any]], bool]], ...] = (
    ("niri.border_width", lambda now: now("niri.border")), ("niri.ring_", lambda now: now("niri.ring")),
    ("niri.shadow_", lambda now: now("niri.shadow")), ("niri.blur_", lambda now: now("niri.blur") or now("terminal.blur")),
    ("niri.animation_speed", lambda now: now("niri.animations")), ("terminal.blur", lambda now: now("terminal.opacity") < 1))
_WORDS = {"24h": "24 hours", "12h": "12 hours", "xy": "Both ways", "x": "Sideways axis", "y": "Upright axis"}


def pretty(choice: str) -> str:
    """'top-left' is for files; people read 'Top left'."""
    text = _WORDS.get(choice, choice.replace("-", " ").replace("_", " "))
    return text[:1].upper() + text[1:]


def lister(field: Field) -> Callable[[Any], list[str]] | None:
    """What a name can be chosen from: installed fonts, cursors or icons."""
    if field.key == "cursor.theme":
        return installed.installed_cursor_themes
    if field.key == "icons.theme":
        return installed.installed_icon_themes
    if field.key in ("terminal.font", "fonts.mono"):
        return lambda ctx: installed.installed_fonts(ctx, monospace=True)
    if field.section == "fonts" or field.name == "font":
        return installed.installed_fonts
    return None


# ---- one control per kind: .widget, maybe .below, and show(value)
class Control:
    below: Gtk.Widget | None = None

    def __init__(self, row: SettingRow):
        self.row = row
        self.quiet = False  # while we set the widget ourselves
        self.widget = self.make(row.field)
        self.name(self.widget)

    def make(self, field: Field) -> Gtk.Widget:
        raise NotImplementedError

    def put(self, value: Any) -> None:
        raise NotImplementedError

    def begin(self) -> None:
        """The row was just switched on: whatever helps to choose a value at once."""

    def show(self, value: Any) -> None:
        self.quiet = True
        self.put(value)
        self.quiet = False

    def changed(self, value: Any) -> None:
        if not self.quiet:
            self.row.set_value(value)

    def name(self, widget: Gtk.Widget) -> None:
        widget.update_property([Gtk.AccessibleProperty.LABEL], [self.row.field.label])


class SwitchControl(Control):
    def make(self, field: Field) -> Gtk.Widget:
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        switch.connect("notify::active", lambda s, _: self.changed(s.get_active()))
        return switch

    def put(self, value: Any) -> None:
        self.widget.set_active(bool(value))


class NumberControl(Control):
    """A slider to play with and a field for exact numbers."""

    def make(self, field: Field) -> Gtk.Widget:
        low, high = field.min if field.min is not None else 0, field.max if field.max is not None else 10000
        whole, span = field.kind == "int", high - low
        step = 1 if whole else 0.01 if span <= 1 else 0.05 if span <= 5 else 0.5
        adjustment = Gtk.Adjustment(lower=low, upper=high, step_increment=step, page_increment=max(step * 5, 1 if whole else 0))
        digits = 0 if whole else 1 if step >= 0.5 else 2
        spin = Gtk.SpinButton(adjustment=adjustment, digits=digits, numeric=True, valign=Gtk.Align.CENTER, width_chars=4)
        self.scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adjustment, draw_value=False, hexpand=True)
        self.name(self.scale)
        adjustment.connect("value-changed", lambda a: self.changed(round(a.get_value()) if whole else round(a.get_value(), 3)))
        self.adjustment, self.below = adjustment, self.scale
        self._typing = False
        spin.connect("changed", self._typed)
        spin.connect("output", lambda _: self._typing)
        if not field.unit:
            return spin
        box = Gtk.Box(spacing=6)
        box.append(spin)
        box.append(dialogs.label(field.unit, "dim-label", wrap=False))
        self.name(spin)
        return box

    def _typed(self, spin: Gtk.SpinButton) -> None:
        """Every key counts, so that a number is not lost if somebody saves or closes the window without Enter. What they are
        typing is left as it is meanwhile, also if it is too small so far."""
        try:
            value = float(spin.get_text().replace(",", "."))
        except ValueError:
            return
        if value != round(self.adjustment.get_value(), spin.get_digits()):
            self._typing = True
            self.adjustment.set_value(value)
            self._typing = False

    def put(self, value: Any) -> None:
        self.adjustment.set_value(value)


class ChoiceControl(Control):
    def make(self, field: Field) -> Gtk.Widget:
        self.choices = field.choices
        down = Gtk.DropDown.new_from_strings([pretty(choice) for choice in field.choices])
        down.set_valign(Gtk.Align.CENTER)
        down.connect("notify::selected", lambda d, _: self.changed(self.choices[d.get_selected()]))
        return down

    def put(self, value: Any) -> None:
        if value in self.choices:
            self.widget.set_selected(self.choices.index(value))


class ColorControl(Control):
    def make(self, field: Field) -> Gtk.Widget:
        editor = self.row.window.editor
        button = ColorButton(field.label, self.changed)
        button.palette = lambda: palette(editor.theme)
        if field.key in desk.READ_ON:
            on, good = desk.READ_ON[field.key]
            button.against = lambda: (editor.get(on), good)
        return button

    def put(self, value: Any) -> None:
        if value:
            self.widget.set_color(value, "" if self.row.is_set else ", automatic")

    def begin(self) -> None:
        self.widget.popup()


class TextControl(Control):
    """One line of text. Every key counts, so that the preview follows; what is not allowed is explained and not kept."""

    def make(self, field: Field) -> Gtk.Widget:
        entry = Gtk.Entry(valign=Gtk.Align.CENTER, hexpand=True, width_chars=16, max_length=600 if field.kind == "list" else 200)
        entry.connect("changed", lambda e: self.changed(self.read(e.get_text())))
        return entry

    def read(self, text: str) -> Any:
        return text

    def write(self, value: Any) -> str:
        return value or ""

    def put(self, value: Any) -> None:
        if self.read(self.widget.get_text()) != value:  # never move the cursor of somebody who is typing
            self.widget.set_text(self.write(value))

    def begin(self) -> None:
        self.widget.grab_focus()


class ListControl(TextControl):
    def make(self, field: Field) -> Gtk.Widget:
        entry = super().make(field)
        entry.set_placeholder_text("One, two, three")
        return entry

    def read(self, text: str) -> list[str]:
        return [part.strip() for part in text.split(",") if part.strip()]

    def write(self, value: Any) -> str:
        return ", ".join(value or [])


class NameControl(Control):
    """A font or theme from the list of what is installed."""

    def make(self, field: Field) -> Gtk.Widget:
        self._text = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=20, use_markup=False)
        box = Gtk.Box(spacing=6)
        box.append(self._text)
        box.append(Gtk.Image(icon_name="go-next-symbolic"))
        button = Gtk.Button(child=box, valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda _: self.begin())
        return button

    def put(self, value: Any) -> None:
        self._text.set_label(dialogs.clean(value or "Choose…", 120))
        self.widget.update_property([Gtk.AccessibleProperty.LABEL], [f"{self.row.field.label}: {value or 'choose'}"])

    def begin(self) -> None:
        field = self.row.field
        Picker(self.row.window, field.label, lister(field), self.row.effective(field.key), self.changed,
               kind="cursor" if field.key == "cursor.theme" else "icons" if field.key == "icons.theme" else "font")


class PathControl(Control):
    def make(self, field: Field) -> Gtk.Widget:
        self._text = Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=22, use_markup=False)
        button = Gtk.Button(child=self._text, valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda _: self.begin())
        return button

    def put(self, value: Any) -> None:
        self._text.set_label(dialogs.clean(Path(value).name, 120) if value else "Choose…")
        self.widget.set_tooltip_text(value or "Choose a picture")

    def begin(self) -> None:
        dialogs.choose_file(self.row, self.row.field.label, dialogs.PICTURES, lambda path: self.changed(str(path)))


CONTROLS: dict[str, type[Control]] = {
    "bool": SwitchControl, "int": NumberControl, "float": NumberControl, "enum": ChoiceControl, "color": ColorControl,
    "line": TextControl, "list": ListControl, "path": PathControl, "name": NameControl}


def palette(theme: Any) -> dict[str, str]:
    """The colours of a theme with their names, for choosing one of them."""
    from onigiri import schema

    return {spec.label: theme.get(spec.key) for spec in schema.fields().values()
            if spec.section == "colors" or spec.name.startswith("color") and spec.section == "terminal"}


class SettingRow(Adw.PreferencesRow):
    __gtype_name__ = "OnigiriSettingRow"

    def __init__(self, window: Window, field: Field, help: str | None = None):
        super().__init__(activatable=False, title=field.label, use_markup=False)
        self.window, self.field = window, field
        self.add_css_class("setting")
        self._shown: Any = object()
        self._slug = ""  # the theme it shows
        self._opened = False  # Change was pressed, but there is no value yet

        self.words = words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True, valign=Gtk.Align.CENTER)
        words.append(dialogs.label(field.label, "setting-title"))
        text = field.help if help is None else help
        self._help = dialogs.label(text, "dim-label", "setting-help")
        self._help.set_visible(bool(text))
        words.append(self._help)
        self._error = dialogs.label("", "error", "setting-help")
        self._error.set_visible(False)
        self._state = dialogs.label("", "dim-label", "setting-state", wrap=False, xalign=0.5)
        self._state.set_ellipsize(Pango.EllipsizeMode.END)
        self._state.set_max_width_chars(18)
        self._change = dialogs.button("Change", "", f"Let this theme set: {field.label}", self.begin, "flat")
        self._reset = dialogs.button("", "edit-clear-symbolic", "", self.reset, "flat", "circular")
        self.control = CONTROLS[field.kind](self) if field.kind != "name" or lister(field) else TextControl(self)

        top = Gtk.Box(spacing=10)
        top.append(words)
        self._untouched = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                  valign=Gtk.Align.CENTER)  # narrow: the words need the room
        self._untouched.append(self._change)
        self._untouched.append(self._state)
        for widget in (self._untouched, self.control.widget, self._reset):
            top.append(widget)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.append(top)
        if self.control.below:
            box.append(self.control.below)
        self.set_child(box)
        if isinstance(self.control, TextControl):
            words.set_hexpand(False)
        self.connect("activate", lambda _: self._enter())
        self.refresh()

    @property
    def is_set(self) -> bool:
        return self.window.editor.is_set(self.field.key)

    def effective(self, key: str) -> Any:
        """What applies now, also if the theme leaves it alone."""
        value = self.window.editor.get(key)
        return self.window.desk.get(key) if value is None else value

    def refresh(self) -> None:
        editor, key = self.window.editor, self.field.key
        value, on, slug = editor.get(key), self.is_set, editor.theme.slug
        self._opened = self._opened and not on and slug == self._slug
        idle = not all(needed(self.effective) for name, needed in NEEDS if key.startswith(name))
        shown = (slug, value, on, self._opened, idle, self.window.yours.get(key))
        if shown == self._shown:
            return
        self._shown, self._slug = shown, slug
        self._complain("")
        self.set_sensitive(not idle)
        visible = value is not None or self._opened
        self.control.show(value) if value is not None else None
        self.control.widget.set_visible(visible)
        if self.control.below:
            self.control.below.set_visible(visible)
        self._change.set_visible(not visible)
        automatic = not on and self.field.kind == "color" and value is not None
        words = "Automatic" if automatic else self._yours()
        self._state.set_label(words)
        self._state.set_width_chars(min(len(words), 12))
        self._state.set_tooltip_text("" if automatic else words)
        self._untouched.set_visible(automatic or not visible)
        self._reset.set_visible((on or self._opened) and self.field.key not in REQUIRED)
        words = "Leave it as it is" if self.field.optional else "Back to automatic"
        self._reset.set_tooltip_text(words)
        self._reset.update_property([Gtk.AccessibleProperty.LABEL], [f"{self.field.label}: {words}"])

    def _yours(self) -> str:
        """What stays as long as the theme says nothing, if that could be found out."""
        value = self.window.yours.get(self.field.key)
        if value in (None, ""):
            return LEFT_ALONE
        if isinstance(value, bool):
            return "Yours: on" if value else "Yours: off"
        if isinstance(value, (int, float)):
            return f"Yours: {value:g} {self.field.unit}".rstrip()
        return f"Yours: {dialogs.clean(pretty(value) if self.field.kind == 'enum' else value, 60)}"

    # ---- what the buttons do
    def start_value(self) -> Any:
        """Where to begin: with what applies now. None if there is nothing sensible, so that a person has to choose."""
        field, now = self.field, self.window.desk.get(self.field.key)
        if field.kind == "color":
            return now or self.window.editor.get("colors.secondary")
        if field.kind == "bool":
            return True if now is None else now
        if field.kind == "enum":
            return now if now in field.choices else field.choices[0]
        if field.kind in ("int", "float"):
            low, high = field.min if field.min is not None else 0, field.max if field.max is not None else now or 0
            return min(high, max(low, low if now is None else now))
        return None

    def begin(self) -> None:
        start = self.start_value()
        if start is not None:
            self.set_value(start)
        elif isinstance(self.control, TextControl):
            self.control.show(None)
            self._opened = True
            self.refresh()
        self.control.begin()

    def _enter(self) -> None:
        """Enter, while the row itself has the focus. A click beside the button does nothing, so it is no use for the mouse."""
        aim = self._change if self._change.get_visible() else self.control.widget
        if not (isinstance(aim, (Gtk.Button, Gtk.MenuButton, Gtk.Switch, Gtk.DropDown)) and aim.activate()):
            aim.child_focus(Gtk.DirectionType.TAB_FORWARD)

    def reset(self) -> None:
        self._opened = False
        self._complain("")
        self.window.editor.unset(self.field.key)
        self.refresh()
        self._change.grab_focus()

    def set_value(self, value: Any) -> None:
        if value in ("", []) and self.field.kind in ("line", "list"):
            self._opened = True  # an empty text means nothing; keep the field open for more typing
            self._complain("")
            self.window.editor.unset(self.field.key)
            return
        try:
            self.window.editor.set(self.field.key, value)
        except ThemeError as error:
            self._complain(dialogs.sentence(error.message.removeprefix(f"{self.field.key}: ")))
        else:
            self._complain("")  # the same value again after a wrong one is nothing new, so nobody refreshes the row

    def _complain(self, text: str) -> None:
        self._error.set_label(text)
        self._error.set_visible(bool(text))
        (self.add_css_class if text else self.remove_css_class)("invalid")


def settings_group(window: Window, fields: Sequence[Field], title: str = "", description: str = "",
                   first: Sequence[Gtk.Widget] = ()) -> tuple[Adw.PreferencesGroup, list[SettingRow]]:
    """A titled group with a row per setting. Rarely needed ones are folded away under "More"."""
    made = dialogs.group(title, description, *first)
    rows = [SettingRow(window, spec) for spec in fields]
    hidden = [row for row in rows if row.field.advanced]
    for row in rows:
        if not row.field.advanced:
            made.add(row)
    if hidden:
        more = dialogs.fold("More", ", ".join(row.field.label for row in hidden))
        for row in hidden:
            more.add_row(row)
        made.add(more)
    return made, rows


# ---- lists of installed things
class Picker(Adw.Dialog):
    """Search and choose from a long list. Fonts are shown in themselves, cursors with their arrow."""

    __gtype_name__ = "OnigiriPicker"

    def __init__(self, window: Window, title: str, names: Callable[[Any], list[str]], now: Any, chosen: Callable[[str], None],
                 kind: str = "font"):
        super().__init__(title=title, content_width=420, content_height=560)
        self.window, self.kind, self._chosen, self._now = window, kind, chosen, now
        self._arrows: dict[str, Gdk.Texture] = {}
        self._filter = Gtk.StringFilter(expression=Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"),
                                        match_mode=Gtk.StringFilterMatchMode.SUBSTRING, ignore_case=True)
        self._search = Gtk.SearchEntry(placeholder_text="Search", hexpand=True)
        self._search.connect("search-changed", lambda entry: self._filter.set_search(entry.get_text()))
        self._search.connect("activate", lambda _: self._take(0))
        header = Adw.HeaderBar()
        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(Adw.Spinner(), "wait")
        view = Adw.ToolbarView(content=self._stack)
        view.add_top_bar(header)
        bar = Adw.Clamp(child=self._search, maximum_size=400, margin_start=12, margin_end=12, margin_bottom=8)
        view.add_top_bar(bar)
        self.set_child(view)
        self.set_focus(self._search)
        self.present(window)
        ctx, job = window.ctx, f"names {kind} {title}"
        dialogs.let_go(self, window.jobs, job)

        def work() -> tuple[list[str], dict[str, xcursor.Picture | None]]:
            found = names(ctx)
            return found, {name: xcursor.load(ctx, name, 32) for name in found} if kind == "cursor" else {}

        window.jobs.look(job, work, self._fill)

    def _fill(self, result: tuple[list[str], dict[str, Any]]) -> None:
        names, pictures = result
        for name, picture in pictures.items():
            if picture:
                self._arrows[name] = Gdk.MemoryTexture.new(picture.width, picture.height, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                                           GLib.Bytes.new(picture.data), picture.width * 4)
        if not names:
            empty = Adw.StatusPage(icon_name="edit-find-symbolic", title="Nothing found", description="None are installed.")
            self._stack.add_named(empty, "list")
            self._stack.set_visible_child_name("list")
            return
        self._model = Gtk.FilterListModel(model=Gtk.StringList.new(names), filter=self._filter)
        selection = Gtk.SingleSelection(model=self._model, autoselect=False, can_unselect=True)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        view = Gtk.ListView(model=selection, factory=factory, single_click_activate=True)
        view.add_css_class("navigation-sidebar")
        view.update_property([Gtk.AccessibleProperty.LABEL], [self.get_title()])
        view.connect("activate", lambda _, position: self._take(position))
        self._stack.add_named(Gtk.ScrolledWindow(child=view, hscrollbar_policy=Gtk.PolicyType.NEVER), "list")
        self._stack.set_visible_child_name("list")
        if self._now in names:
            position = names.index(self._now)
            selection.set_selected(position)
            GLib.idle_add(lambda: view.scroll_to(position, Gtk.ListScrollFlags.NONE, None) and False)

    @staticmethod
    def _setup(_: Any, item: Gtk.ListItem) -> None:
        box = Gtk.Box(spacing=12, margin_top=5, margin_bottom=5)
        box.append(Gtk.Image(pixel_size=24, visible=False))
        text = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, use_markup=False)
        box.append(text)
        item.set_child(box)

    def _bind(self, _: Any, item: Gtk.ListItem) -> None:
        name = item.get_item().get_string()
        image = item.get_child().get_first_child()
        text = image.get_next_sibling()
        text.set_label(dialogs.clean(name, 120))
        if self.kind == "font":
            attributes = Pango.AttrList()
            attributes.insert(Pango.attr_family_new(name))
            attributes.insert(Pango.attr_scale_new(1.15))
            text.set_attributes(attributes)
        arrow = self._arrows.get(name)
        image.set_visible(self.kind == "cursor")  # also without a picture, so that the names line up
        if arrow:
            image.set_from_paintable(arrow)

    def _take(self, position: int) -> None:
        item = self._model.get_item(position) if hasattr(self, "_model") else None
        if item:
            self.close()
            self._chosen(item.get_string())
