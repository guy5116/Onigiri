"""What every page is made of."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from onigiri import schema
from onigiri.gui import dialogs
from onigiri.gui.rows import SettingRow, settings_group
from onigiri.schema import Field

if TYPE_CHECKING:
    from onigiri.gui.window import Window


class Page:
    title = ""
    intro = ""  # one or two sentences below the title
    content = "ls"  # what the terminal in the preview shows meanwhile

    def __init__(self, window: Window):
        self.window = window
        self.editor = window.editor
        self.id = ""
        self.widget: Gtk.Widget
        self.rows: list[SettingRow] = []

    def build(self) -> Gtk.Widget:
        return self.scrolled(self.groups())

    def groups(self) -> Iterable[Gtk.Widget]:
        raise NotImplementedError

    def scrolled(self, parts: Iterable[Gtk.Widget], width: int = 620) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22, margin_top=10, margin_bottom=30, margin_start=14,
                      margin_end=14)
        box.append(self.heading())
        for part in parts:
            box.append(part)
        self.scroller = Gtk.ScrolledWindow(child=Adw.Clamp(child=box, maximum_size=width), hscrollbar_policy=Gtk.PolicyType.NEVER)
        return self.scroller

    def heading(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = Gtk.Label(label=self.title, xalign=0, wrap=True, accessible_role=Gtk.AccessibleRole.HEADING)
        title.add_css_class("page-title")
        box.append(title)
        if self.intro:
            box.append(dialogs.label(self.intro, "dim-label"))
        return box

    def settings(self, fields: Sequence[Field], title: str = "", description: str = "") -> Adw.PreferencesGroup:
        """A group of setting rows that are kept up to date from now on."""
        made, rows = settings_group(self.window, fields, title, description)
        self.rows += rows
        return made

    # ---- called by the window
    def refresh(self) -> None:
        """The theme was edited, or this page is shown again after it was."""
        for row in self.rows:
            row.refresh()

    def shown(self) -> None: ...

    def hidden(self) -> None: ...

    def disk_changed(self) -> None:
        """Files or the state of the desktop may have changed."""

    def busy(self, busy: bool) -> None:
        """A change is being made; other changes have to wait."""

    def search(self) -> bool:
        """Put the cursor into the page's search field. False if there is none."""
        return False


class SettingsPage(Page):
    """A page that is nothing but settings: (title, description, sections or setting names)."""

    parts: tuple[tuple[str, str, tuple[str, ...]], ...] = ()

    def groups(self) -> Iterable[Gtk.Widget]:
        for title, description, names in self.parts:
            found = choose(names)
            if found:
                yield self.settings(found, title, description)


def choose(names: Iterable[str]) -> list[Field]:
    """Fields by full name, by section, or by the beginning of a name ("niri.shadow*"). Unknown ones are passed over."""
    known = schema.fields()
    found: dict[str, Field] = {}
    for name in names:
        if name in known:
            found[name] = known[name]
        elif name.endswith("*"):
            found |= {key: spec for key, spec in known.items() if key.startswith(name[:-1])}
        else:
            found |= {key: spec for key, spec in known.items() if spec.section == name}
    return [spec for key, spec in found.items() if key not in {n[1:] for n in names if n.startswith("-")}]
