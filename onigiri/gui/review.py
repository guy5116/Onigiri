"""Before anything changes: what would change, per app, in plain words, with the exact difference one click away.

The plan is made in the background. Leaving an app out makes a new one, because apps can share a file. When Apply is pressed,
the theme is saved and planned once more: what is written is what was shown, or it is shown again.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from gi.repository import Adw, GLib, Gtk

from onigiri.engine import Outcome, Plan
from onigiri.errors import ConflictError, OnigiriError
from onigiri.gui import dialogs
from onigiri.stage import FileChange, SettingChange, count
from onigiri.targets import Target
from onigiri.theme import Theme

if TYPE_CHECKING:
    from onigiri.gui.window import Window


class Changed(Exception):
    """Something is different from what was shown. Carries the new plan."""

    def __init__(self, plan: Plan):
        super().__init__()
        self.plan = plan


def alike(a: Plan, b: Plan) -> bool:
    return a.files == b.files and a.settings == b.settings


def summary(files: Sequence[FileChange], settings: Sequence[SettingChange]) -> str:
    """'2 new files, 1 changed file and 3 settings'"""
    kinds = [f.kind for f in files]
    words = {"create": "new", "change": "changed", "delete": "deleted"}
    parts = [count(kinds.count(kind), f"{word} file") for kind, word in words.items() if kind in kinds]
    parts += [count(len(settings), "setting")] if settings else []
    return " and ".join(filter(None, (", ".join(parts[:-1]), parts[-1]))) if parts else "nothing"


def amount(files: Sequence[FileChange], settings: Sequence[SettingChange]) -> str:
    """'3 files and 1 setting'"""
    return " and ".join(count(len(some), thing) for some, thing in ((files, "file"), (settings, "setting")) if some) or "nothing"


def setting_words(setting: SettingChange) -> tuple[str, str]:
    """(name, "before → after") without the quoting that the programs use for themselves."""
    name = setting.key.split(" ")[-1].removeprefix("config:").replace("_", " ").replace("-", " ")
    tidy = lambda value: "not set" if value is None else dialogs.clean(value.strip("'\"[]"), 60) or "empty"  # noqa: E731
    return name[:1].upper() + name[1:], f"{tidy(setting.before)} → {tidy(setting.after)}"


def change_rows(window: Window, files: Sequence[FileChange], settings: Sequence[SettingChange],
                shared: Callable[[FileChange], str] = lambda change: "") -> list[Gtk.Widget]:
    """A row per file that opens to its diff, and one row with all settings. The diff is made when it is first looked at."""
    rows: list[Gtk.Widget] = []
    verbs = {"create": "New file", "change": "Changed", "delete": "Deleted"}
    for change in files:
        made = dialogs.fold(window.ctx.tilde(change.path), verbs[change.kind] + shared(change))
        made.connect("notify::expanded", _open_diff, change, window)
        rows.append(made)
    if settings:
        made = dialogs.fold(count(len(settings), "setting"), "Not kept in files")
        for setting in settings:
            name, words = setting_words(setting)
            made.add_row(dialogs.row(name, words))
        rows.append(made)
    return rows


def _open_diff(expander: Adw.ExpanderRow, _: Any, change: FileChange, window: Window) -> None:
    if expander.get_expanded() and not getattr(expander, "filled", False):
        expander.filled = True
        expander.add_row(Gtk.ListBoxRow(child=dialogs.diff_view(change.diff(window.ctx)), activatable=False, focusable=False))


class Review(Adw.Dialog):
    __gtype_name__ = "OnigiriReview"

    def __init__(self, window: Window, theme: Theme | None = None, only: Sequence[str] | None = None):
        super().__init__(title="Review", content_width=640, content_height=680)
        self.window = window
        self.own = theme is None  # the theme in the editor, which is saved on Apply
        self.theme = window.editor.snapshot() if theme is None else replace(theme, _cache={})
        self.only = only
        self.left_out: dict[str, Target] = {}
        self.plan: Plan | None = None
        self._applying = False
        self._scrolled = 0.0
        self._pressed = ""  # the app whose switch was used last
        self._switch: Gtk.Switch | None = None
        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(self._wait(), "wait")
        self.button = dialogs.button("Apply", "", "", self.apply, "suggested-action", "pill")
        self.button.set_sensitive(False)
        self._safe = dialogs.label("", "dim-label", "caption", xalign=0.5)
        self._safe.set_justify(Gtk.Justification.CENTER)
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=8, margin_bottom=12, margin_start=12,
                         margin_end=12)
        bottom.append(self._safe)
        self.button.set_halign(Gtk.Align.CENTER)
        bottom.append(self.button)
        view = Adw.ToolbarView(content=self._stack)
        view.add_top_bar(Adw.HeaderBar())
        view.add_bottom_bar(bottom)
        self.set_child(view)
        self.connect("closed", lambda _: setattr(window, "on_progress", lambda text: None))
        window.on_progress = self._progress
        dialogs.let_go(self, window.jobs, "plan")
        self.make_plan()

    def _wait(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.CENTER)
        box.append(Adw.Spinner(width_request=36, height_request=36))
        self._doing = dialogs.label("Looking at your configs", "dim-label", xalign=0.5)
        box.append(self._doing)
        return box

    def _progress(self, text: str) -> None:
        self._doing.set_label(text)

    # ---- planning
    def make_plan(self) -> None:
        engine, theme, only, skip = self.window.engine, replace(self.theme, _cache={}), self.only, sorted(self.left_out)
        self.button.set_sensitive(False)
        self.window.jobs.look("plan", lambda: engine.plan(theme, only, skip), self.show_plan, self._failed)

    def _failed(self, error: BaseException) -> None:
        self.close()
        self.window.show_error(error, "This theme cannot be applied")

    def show_plan(self, plan: Plan) -> None:
        self.plan, self._switch = plan, None
        page = self._page(plan)
        old = self._stack.get_child_by_name("plan")
        if old:
            self._scrolled = old.get_vadjustment().get_value()
            self._stack.remove(old)
        self._stack.add_named(page, "plan")
        self._stack.set_visible_child_name("plan")
        if self._scrolled:
            GLib.idle_add(lambda: page.get_vadjustment().set_value(self._scrolled) and False)
        nothing = plan.empty and not plan.fatal
        self.button.set_sensitive(not plan.fatal)
        # The keyboard goes on where it was. At first that is Apply: the list above can be longer than anybody wants to Tab
        (self._switch or self.button).grab_focus()
        self.button.set_label("Apply" if not nothing else "Close" if self._done(plan) else "Use this theme")
        self._safe.set_label("Leave out the apps with a problem, or fix it first." if plan.fatal else
                             "" if nothing else "Your configs are backed up first. You can undo this with one click.")
        self._safe.set_visible(bool(self._safe.get_label()))

    # ---- what is shown
    def _page(self, plan: Plan) -> Gtk.ScrolledWindow:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=6, margin_bottom=18, margin_start=14,
                      margin_end=14)
        box.append(self._headline(plan))
        for part in (self._problems(plan), self._notes(plan), self._changes(plan), self._quiet(plan)):
            if part:
                box.append(part)
        return Gtk.ScrolledWindow(child=Adw.Clamp(child=box, maximum_size=600), hscrollbar_policy=Gtk.PolicyType.NEVER)

    def _headline(self, plan: Plan) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        name = dialogs.clean(plan.theme.name, 60)
        if plan.empty:
            text, more = f"{name} is already in place", "There is nothing to change."
        else:
            touched = sum(1 for target in plan.targets if any(plan.of(target)))
            text = f"{name} changes {count(touched, 'app')}"
            more = f"That is {summary(plan.files, plan.settings)}. Nothing has been written yet."
        box.append(dialogs.label(text, "title-2"))
        box.append(dialogs.label(more, "dim-label"))
        return box

    def _problems(self, plan: Plan) -> Gtk.Widget | None:
        if not plan.problems:
            return None
        names = {target.id: target.name for target in _targets()}
        rows = []
        for problem in plan.problems:
            made = dialogs.row(f"{names.get(problem.target, problem.target)}: {problem.message}", problem.hint)
            made.set_title_lines(0)
            icon = Gtk.Image(icon_name="dialog-warning-symbolic", valign=Gtk.Align.CENTER)
            icon.add_css_class("error" if problem.fatal else "warning")
            made.add_prefix(icon)
            if problem.fatal and problem.target in names and problem.target not in self.left_out:
                made.add_suffix(dialogs.button("Leave out", "", f"Go on without {names[problem.target]}",
                                               lambda target=problem.target: self.leave_out(target, True)))
            rows.append(made)
        fatal = bool(plan.fatal)
        return dialogs.group("This is in the way" if fatal else "Worth knowing",
                             "Nothing can be applied until these are solved or left out." if fatal else "", *rows)

    @staticmethod
    def _notes(plan: Plan) -> Gtk.Widget | None:
        rows = []
        for text in plan.notes:
            made = dialogs.row(dialogs.sentence(text))
            made.set_title_lines(0)
            rows.append(made)
        return dialogs.group("Notes", "", *rows) if rows else None

    def _changes(self, plan: Plan) -> Gtk.Widget | None:
        rows = []
        for target in _targets():
            if target.id in self.left_out:
                rows.append(self._app(target, plan, [], []))
            elif target in plan.targets and any(changes := plan.of(target)):
                rows.append(self._app(target, plan, *changes))
        words = "Switch an app off to leave it as it is this time." if self.only is None else ""
        return dialogs.group("Apps", words, *rows) if rows else None

    def _app(self, target: Target, plan: Plan, files: list[FileChange], settings: list[SettingChange]) -> Gtk.Widget:
        out = target.id in self.left_out
        words = "Left out this time" if out else summary(files, settings)
        made = dialogs.fold(target.name, words, enable_expansion=not out)
        switch = Gtk.Switch(active=not out, valign=Gtk.Align.CENTER, tooltip_text=f"Change {target.name}")
        switch.update_property([Gtk.AccessibleProperty.LABEL], [f"Change {target.name}"])
        switch.connect("notify::active", lambda s, _: self.leave_out(target.id, not s.get_active()))
        if self.only is None:
            made.add_suffix(switch)
            if target.id == self._pressed:
                self._switch = switch

        def shared(change: FileChange) -> str:
            others = [t.name for t in plan.owners.get(str(change.path), ()) if t is not target]
            return f", together with {', '.join(others)}" if others else ""

        made.connect("notify::expanded", self._open_app, files, settings, shared)
        return made

    def _open_app(self, expander: Adw.ExpanderRow, _: Any, files: list[FileChange], settings: list[SettingChange],
                  shared: Callable[[FileChange], str]) -> None:
        if expander.get_expanded() and not getattr(expander, "filled", False):
            expander.filled = True
            for made in change_rows(self.window, files, settings, shared):
                expander.add_row(made)

    @staticmethod
    def _quiet(plan: Plan) -> Gtk.Widget | None:
        """What stays as it is, folded away."""
        same = [target.name for target in plan.targets if not any(plan.of(target))]
        rows: list[Gtk.Widget] = []
        if same:
            made = dialogs.fold(f"{count(len(same), 'app')} already fit")
            for name in same:
                made.add_row(dialogs.row(name))
            rows.append(made)
        skipped = [target for target in _targets() if target.id in plan.theme.skip and target not in plan.targets]
        if skipped:
            made = dialogs.fold(f"{count(len(skipped), 'app')} that this theme leaves alone",
                                "You can change this on the page Apps")
            for target in skipped:
                made.add_row(dialogs.row(target.name))
            rows.append(made)
        if plan.absent:
            made = dialogs.fold(f"{count(len(plan.absent), 'app')} that cannot be themed here")
            names = {target.id: target.name for target in _targets()}
            for target, why in plan.absent.items():
                made.add_row(dialogs.row(names.get(target, target), dialogs.sentence(why)))
            rows.append(made)
        return dialogs.group("Not affected", "", *rows) if rows else None

    def leave_out(self, target: str, out: bool) -> None:
        if out:
            self.left_out[target] = next(t for t in _targets() if t.id == target)
        else:
            self.left_out.pop(target, None)
        self._pressed = target
        self.make_plan()

    # ---- doing it
    def _done(self, plan: Plan) -> bool:
        """There is nothing to write, and not even a note to make that this theme is in use now."""
        return plan.empty and (self.window.was_applied(plan.theme) or plan.partial and plan.theme.slug == self.window.current)

    def apply(self) -> None:
        plan, window = self.plan, self.window
        if not plan or self._applying or window.jobs.changing:
            return
        if self._done(plan):
            self.close()
            return
        if self.own:
            editor = window.editor
            try:  # without edits there is nothing to save, and an included theme stays one
                self.theme = editor.save() if editor.dirty or editor.changed_elsewhere else editor.theme
            except (OnigiriError, OSError) as error:
                self.close()
                if editor.dirty and isinstance(error, ConflictError):
                    window.save()  # asks what to do about it
                else:
                    window.show_error(error, "Nothing was applied")
                return
        theme, only, skip, engine = replace(self.theme, _cache={}), self.only, sorted(self.left_out), window.engine

        def work() -> Outcome:
            fresh = engine.plan(theme, only, skip)
            if not alike(fresh, plan):
                raise Changed(fresh)
            return engine.apply(fresh)

        self._applying = True
        self.set_can_close(False)
        self._stack.set_visible_child_name("wait")
        self.button.set_sensitive(False)
        window.change("Applying the theme", work, self._applied, self._not_applied)

    def _applied(self, outcome: Outcome) -> None:
        self._finish()
        self.force_close()
        name = "Hotkeys" if self.only == ["niri"] else dialogs.clean(self.theme.name, 60)
        self.window.changed_desktop(f"{name} applied." if outcome.backup else f"{name} already in place.", outcome)

    def _not_applied(self, error: BaseException) -> None:
        self._finish()
        self.window.read_state()
        if isinstance(error, Changed):
            self.show_plan(error.plan)
            self._safe.set_label("Something changed since you opened this. Please look again, then press Apply.")
            self._safe.set_visible(True)
            return
        self.force_close()
        self.window.show_error(error, "The theme was not applied")

    def _finish(self) -> None:
        self._applying = False
        self.set_can_close(True)


def _targets() -> tuple[Target, ...]:
    from onigiri.targets import all_targets

    return all_targets()
