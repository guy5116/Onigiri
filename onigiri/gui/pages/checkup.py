"""What `onigiri doctor` finds."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from gi.repository import Adw, Gtk

from onigiri.doctor import Finding, examine
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page

SIGNS = {"bad": ("dialog-warning-symbolic", "error", "Problem"), "warn": ("dialog-warning-symbolic", "warning", "Worth a look"),
         "ok": ("object-select-symbolic", "success", "Fine")}
# A command that a finding suggests -> the button that does the same here
WAYS: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "onigiri recover": ("Put things back", lambda window: window.recover()),
    "onigiri undo": ("Go on", lambda window: window.undo_apply()),
    **dict.fromkeys(("onigiri backup create", "onigiri backup list", "onigiri eject"),
                    ("Open Backups", lambda window: window.go("backups"))),
    "onigiri apply": ("Review", lambda window: window.attempt(
        lambda: window.review(window.editor.library.load(window.current))))}


class PAGE(Page):
    title = "Check-up"
    intro = ("Looks for damaged backups, broken themes, files that are not yours, and changes made since you applied. It changes "
             "nothing.")

    def groups(self) -> Iterable[Gtk.Widget]:
        self._again = dialogs.button("Check again", "", "", self.look, "pill")
        self._again.set_halign(Gtk.Align.CENTER)
        self._place = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        return self._place, self._again

    def shown(self) -> None:
        self.look()

    def hidden(self) -> None:
        self.window.jobs.forget("check-up")

    def look(self) -> None:
        self._show(Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER))
        self._again.set_sensitive(False)
        ctx = self.window.ctx
        self.window.jobs.look("check-up", lambda: list(examine(ctx)), self._fill, self._failed)

    def _failed(self, error: BaseException) -> None:
        self._again.set_sensitive(True)
        self._show(dialogs.label("The check-up could not be finished.", "error"))
        self.window.show_error(error)

    def _show(self, *widgets: Gtk.Widget) -> None:
        while child := self._place.get_first_child():
            self._place.remove(child)
        for widget in widgets:
            self._place.append(widget)

    def _fill(self, findings: list[Finding]) -> None:
        self._again.set_sensitive(True)
        problems = [finding for finding in findings if finding.level != "ok"]
        fine = [finding for finding in findings if finding.level == "ok"]
        groups = []
        if problems:
            groups.append(dialogs.group("Worth a look", "", *(self._row(finding) for finding in problems)))
        if fine:
            groups.append(dialogs.group("All is well" if not problems else "Fine", "", *(self._row(finding) for finding in fine)))
        self._show(*groups)

    def _row(self, finding: Finding) -> Gtk.Widget:
        icon, look, words = SIGNS[finding.level]
        way = next((way for command, way in WAYS.items() if command in finding.hint), None)
        made = dialogs.row(dialogs.sentence(finding.message), "" if way else finding.hint)
        if way:
            made.add_suffix(dialogs.button(way[0], "", "", lambda: way[1](self.window)))
        made.set_title_lines(0)
        made.set_subtitle_selectable(True)
        image = Gtk.Image(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=words)
        image.add_css_class(look)
        made.add_prefix(image)
        return made
