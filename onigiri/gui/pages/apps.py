"""Every app Onigiri knows: whether it is here, what a theme changes in it, and a switch to leave it alone."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from gi.repository import Adw, Gtk

from onigiri import schema
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page
from onigiri.targets import Target, all_targets

# Sections that have a page of their own. Settings of any other section, also of future ones, are shown here.
ELSEWHERE = {"colors", "wallpaper", "terminal", "fonts", "cursor", "icons", "niri", "keys", "launcher", "bar", "notifications",
             "prompt", "fetch", "fastfetch", "boot"}


class PAGE(Page):
    title = "Apps and Claude Code"
    content = "claude"
    intro = "A theme changes every app that is installed. Switch one off, and this theme leaves it as it is."

    def groups(self) -> Iterable[Gtk.Widget]:
        self._switches: dict[str, Gtk.Switch] = {}
        self._quiet = False
        self._filled: Any = None
        self._place = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self._place.append(Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER))
        found = {section: fields for section, fields in schema.by_section().items() if section not in ELSEWHERE}
        for section in sorted(found, key=lambda section: section != "claude"):  # what people look for comes first
            yield self.settings(found[section], schema.SECTIONS.get(section, section.capitalize()))
        yield self._place
        self.look()

    def look(self) -> None:
        ctx = self.window.ctx
        self.window.jobs.look("apps", lambda: [(target, target.detect(ctx)) for target in all_targets()], self._fill)

    def _fill(self, found: list[tuple[Target, str | None]]) -> None:
        if found == self._filled:
            return
        self._filled = found
        while child := self._place.get_first_child():
            self._place.remove(child)
        self._switches = {}
        here = [target for target, why in found if not why]
        self._place.append(dialogs.group(f"On this computer ({len(here)})", "", *(self._row(target) for target in here)))
        absent = [(target, why) for target, why in found if why]
        if absent:
            fold = dialogs.fold(f"{len(absent)} more that Onigiri can theme", "They are not installed or not used here")
            for target, why in absent:
                fold.add_row(dialogs.row(target.name, f"{dialogs.sentence(why)} {target.summary}"))
            self._place.append(dialogs.group("", "", fold))
        self.refresh()

    def _switched(self, name: str, on: bool) -> None:
        if not self._quiet:
            self.editor.set_skip(name, not on)

    def _row(self, target: Target) -> Gtk.Widget:
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        switch.update_property([Gtk.AccessibleProperty.LABEL], [f"Theme {target.name}"])
        switch.connect("notify::active", lambda s, _: self._switched(target.id, s.get_active()))
        self._switches[target.id] = switch
        return dialogs.row(target.name, target.summary, switch, activate=switch)

    def refresh(self) -> None:
        super().refresh()
        self._quiet = True
        for name, switch in self._switches.items():
            switch.set_active(name not in self.editor.theme.skip)
        self._quiet = False

    def disk_changed(self) -> None:
        self.look()
