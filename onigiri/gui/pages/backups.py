"""Backups: make one, look inside, compare with now, go back to it, take it elsewhere."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gtk

from onigiri.backup import Backup
from onigiri.engine import Outcome
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page
from onigiri.gui.review import amount, change_rows, count
from onigiri.stage import FileChange, SettingChange
from onigiri.targets import Target, all_targets

KINDS = {"manual": "Made by you", "auto": "Automatic", "imported": "Imported"}
SHOWN = 12  # automatic backups that are listed right away


class PAGE(Page):
    title = "Backups"
    intro = "Onigiri copies your configs before every change. You can make a backup yourself at any time."

    def groups(self) -> Iterable[Gtk.Widget]:
        self._filled: Any = None
        self._note = Adw.EntryRow(title="Note, if you like", max_length=120)
        self._note.connect("entry-activated", lambda _: self.back_up())
        self._now = dialogs.button("Back up now", "", "", self.back_up, "suggested-action")
        self._note.add_suffix(self._now)
        self._undo = dialogs.button("Take it back", "", "", lambda: self.window.undo_apply(self.window.last_change))
        self._last = dialogs.row("Last change to your desktop", "", self._undo)
        self._place = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        bring = dialogs.button("Import a backup", "", "", self.choose_import, "flat")
        bring.set_halign(Gtk.Align.CENTER)
        yield dialogs.group("", "", self._note)
        yield dialogs.group("", "", self._last)
        yield self._place
        yield bring
        self._out = dialogs.button("Remove…", "", "", self.eject)
        yield dialogs.group("", "", dialogs.row("Remove Onigiri from all configs",
                                                "Takes out its lines and files. Your themes and "
                                                "backups stay.", self._out))
        self.load()

    def disk_changed(self) -> None:
        self.load()

    def busy(self, busy: bool) -> None:
        self._now.set_sensitive(not busy)
        self._out.set_sensitive(not busy)
        self._undo.set_sensitive(not busy and bool(self.window.last_change))

    # ---- the list
    def load(self) -> None:
        engine = self.window.engine
        self.window.jobs.look("backups", lambda: (engine.backups.list(), engine.state()), self._fill)

    def _fill(self, found: tuple[list[Backup], dict]) -> None:
        if found == self._filled:
            return
        self._filled = found
        backups, state = found
        history = state["history"]
        self._needed = {step.get("backup") for step in history}
        last = history[-1] if history else None
        self._last.set_subtitle(f"{_words(last.get('note', ''))}, {dialogs.when(last.get('time', 0))}" if last else
                                "Nothing has been changed yet")
        self._undo.set_sensitive(bool(last) and not self.window.jobs.changing)
        while child := self._place.get_first_child():
            self._place.remove(child)
        first = state.get("baseline")
        own = [b for b in backups if b.kind != "auto" and b.id != first]
        before = [b for b in backups if b.id == first]
        automatic = [b for b in backups if b.kind == "auto"]
        if own:
            self._place.append(dialogs.group("Yours", "", *(self._row(b) for b in own)))
        if before:
            self._place.append(dialogs.group("Before Onigiri",
                                             "How everything looked before the first theme. It is never deleted "
                                             "automatically.", *(self._row(b) for b in before)))
        if automatic:
            rows: list[Gtk.Widget] = [self._row(b) for b in automatic[:SHOWN]]
            if len(automatic) > SHOWN:
                more = dialogs.fold(f"{len(automatic) - SHOWN} older ones")
                for backup in automatic[SHOWN:]:
                    more.add_row(self._row(backup))
                rows.append(more)
            self._place.append(dialogs.group("Automatic", "Only the files that a change was about to touch.", *rows))
        if not backups:
            self._place.append(dialogs.nothing_yet("No backups yet",
                                                   "Make one now, or apply a theme: then the first one is made by "
                                                   "itself."))

    def _row(self, backup: Backup) -> Gtk.Widget:
        files = sum(1 for entry in backup.entries if entry.sha256)
        title = _words(backup.note) if backup.note else KINDS.get(backup.kind, "Backup")
        made = dialogs.row(title, f"{dialogs.when(backup.created)}, {count(files, 'file')}, {dialogs.size(backup.size)}")
        made.set_activatable(True)
        made.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        made.connect("activated", lambda _: self.look(backup))
        return made

    def look(self, backup: Backup) -> None:
        Look(self, backup, backup.id in self._needed).present(self.window)

    # ---- making them, moving them
    def back_up(self) -> None:
        note, engine = self._note.get_text().strip(), self.window.engine

        def done(made: Backup) -> None:
            self._note.set_text("")
            files = sum(1 for entry in made.entries if entry.sha256)
            self.window.toast(f"Backed up {count(files, 'file')} and {count(len(made.settings), 'setting')}.")
            self.window.tell_all("Left out of the backup", made.skipped)
            self.load()

        self.window.jobs.change("Backing up your configs", lambda: engine.backup_now(note), done)

    def choose_import(self) -> None:
        dialogs.choose_file(self.window, "Import a backup", dialogs.BACKUPS, self.import_file)

    def import_file(self, path: Path) -> None:
        store = self.window.engine.backups

        def done(made: Backup) -> None:
            self.load()
            self.window.toast("Imported. Compare it with now before you restore it.")

        self.window.jobs.change("Importing the backup", lambda: store.import_(path), done)

    def eject(self) -> None:
        engine = self.window.engine

        def done(outcome: Outcome) -> None:
            self.window.changed_desktop("Onigiri is out of your configs." if outcome.files else "Onigiri was in none of them.",
                                        outcome)

        dialogs.ask(self.window, "Remove Onigiri from all configs?",
                    "Your apps look as they did without it. Your themes and backups "
                    "stay, and you can undo this. The boot look has its own way back, on the page Boot.",
                    [("remove", "Remove", "destructive")],
                    lambda _: self.window.jobs.change("Removing Onigiri from your configs", engine.eject, done))

    # ---- for dev/gui-shot
    def shoot_look(self) -> None:
        def done(made: Backup) -> None:
            niri = self.window.ctx.config / "niri/cfg/look.kdl"
            niri.write_text(niri.read_text().replace("gaps 12", "gaps 30"))
            self.load()
            self.look(made)

        self.window.jobs.change("Backing up", lambda: self.window.engine.backup_now("Before the weekend"), done)


def _words(note: str) -> str:
    """The engine's short notes, for people: "apply ume" -> "Before applying ume"."""
    for start, words in (("apply ", "Before applying "), ("undo ", "Before undoing: "), ("restore ", "Before restoring "),
                         ("eject", "Before removing Onigiri")):
        if note.startswith(start):
            return dialogs.clean(words + note.removeprefix(start), 120)
    return dialogs.clean(note, 120) or "Backup"


class Look(Adw.Dialog):
    """One backup: what restoring it would change right now, what is in it, and what can be done with it."""

    __gtype_name__ = "OnigiriBackup"

    def __init__(self, page: PAGE, backup: Backup, needed: bool):
        super().__init__(title="Backup", content_width=600, content_height=660)
        self.page, self.window, self.backup, self.needed = page, page.window, backup, needed
        self.only: list[str] | None = None
        self.changes: tuple[Sequence[FileChange], Sequence[SettingChange]] = ((), ())
        self._box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=14, margin_end=14, margin_top=4,
                            margin_bottom=18)
        self._box.append(dialogs.label(_words(backup.note), "title-2"))
        theme = f", while {dialogs.clean(backup.theme, 60)} was in use" if backup.theme else ""
        self._box.append(dialogs.label(f"{KINDS.get(backup.kind, 'Backup')}, {dialogs.when(backup.created)}{theme}", "dim-label"))
        self._difference = Adw.Bin()
        self._box.append(self._difference)
        self._box.append(self._apps())
        self._box.append(self._inside())
        self._box.append(self._more())
        self.button = dialogs.button("Restore", "", "", self.restore, "suggested-action", "pill")
        self.button.set_halign(Gtk.Align.CENTER)
        self.button.set_margin_top(8)
        self.button.set_margin_bottom(12)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self._box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        view.add_bottom_bar(self.button)
        self.set_child(view)
        self.connect("closed", lambda _: self.window.jobs.forget("compare"))
        self.compare()

    # ---- compared with now
    def compare(self) -> None:
        self.button.set_sensitive(False)
        self._difference.set_child(Adw.Spinner(width_request=28, height_request=28))
        engine, name, only = self.window.engine, self.backup.id, self.only
        self.window.jobs.look("compare", lambda: engine.restore(name, only), self._compared, self._failed)

    def _failed(self, error: BaseException) -> None:
        text = getattr(error, "message", "") or str(error)
        self._difference.set_child(dialogs.label(dialogs.sentence(text), "error"))
        if not text or not hasattr(error, "message"):
            self.window.show_error(error)

    def _compared(self, changes: tuple[list[FileChange], list[SettingChange]]) -> None:
        self.changes = changes
        files, settings = changes
        if not files and not settings:
            self._difference.set_child(dialogs.group("Compared with now", "Everything already is as in this backup."))
            return
        self.button.set_sensitive(not self.window.jobs.changing)
        self._difference.set_child(dialogs.group("Compared with now",
                                                 f"Restoring changes {amount(files, settings)}. Lines with + "
                                                 "come back, lines with - go away.", *change_rows(self.window, files, settings)))

    def _apps(self) -> Gtk.Widget:
        """Restore everything, or only some apps. Which apps a backup covers is worked out in the background."""
        self._fold = dialogs.fold("Only some apps", "Now: everything in this backup", show_enable_switch=True,
                                  enable_expansion=False)
        self._fold.connect("notify::enable-expansion", lambda *_: self._choose())
        self._checks: dict[str, Gtk.CheckButton] = {}
        store, backup, ctx = self.window.engine.backups, self.backup, self.window.ctx

        def work() -> list[Target]:
            paths = [store.path_of(entry) for entry in backup.entries]
            settings = {(provider, key) for provider, key, _ in backup.settings}
            found = []
            for target in all_targets():
                sources = target.sources(ctx)
                if settings & set(sources.settings) or any(p == s or p.is_relative_to(s) for s in sources.paths for p in paths):
                    found.append(target)
            return found

        def done(targets: list[Target]) -> None:
            for target in targets:
                check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
                check.update_property([Gtk.AccessibleProperty.LABEL], [f"Restore {target.name}"])
                check.connect("toggled", lambda *_: self._choose())
                self._checks[target.id] = check
                row = dialogs.row(target.name)
                row.add_prefix(check)
                row.set_activatable_widget(check)
                self._fold.add_row(row)

        self.window.jobs.look("backup apps", work, done)
        return dialogs.group("", "", self._fold)

    def _choose(self) -> None:
        only = [name for name, check in self._checks.items() if check.get_active()] if self._fold.get_enable_expansion() else None
        self._fold.set_subtitle("Now: everything in this backup" if only is None else f"Now: {count(len(only), 'app')}")
        if only != self.only:
            self.only = only
            self.compare()

    # ---- what is in it
    def _inside(self) -> Gtk.Widget:
        backup, ctx, store = self.backup, self.window.ctx, self.window.engine.backups
        fold = dialogs.fold("What is inside", f"{count(len(backup.entries), 'file')}, {count(len(backup.settings), 'setting')}")

        def fill(*_: object) -> None:
            if not fold.get_expanded() or getattr(fold, "filled", False):
                return
            fold.filled = True
            lines = [ctx.tilde(store.path_of(e)) + ("" if e.sha256 else "  (did not exist)") for e in backup.entries]
            lines += [f"{key} = {'not set' if value is None else value}" for _, key, value in backup.settings]
            fold.add_row(Gtk.ListBoxRow(child=dialogs.diff_view("\n".join(" " + line for line in lines)), activatable=False,
                                        focusable=False))

        fold.connect("notify::expanded", fill)
        return dialogs.group("", "", fold)

    def _more(self) -> Gtk.Widget:
        delete = dialogs.button("Delete", "", "", self.delete, "destructive-action")
        delete.set_sensitive(not self.needed)
        words = "It is needed to undo a change" if self.needed else "For good"
        return dialogs.group("", "", dialogs.row("Export", "As one file. It holds your configs in readable form.",
                                                 dialogs.button("Export…", "", "", self.export)),
                             dialogs.row("Delete this backup", words, delete))

    # ---- doing something
    def restore(self) -> None:
        files, settings = self.changes
        engine, name = self.window.engine, self.backup.id

        def answered(_: str) -> None:
            self.close()
            self.window.jobs.change("Restoring the backup", lambda: engine.commit_restore(name, files, settings),
                                    lambda outcome: self.window.changed_desktop("Restored.", outcome),
                                    lambda error: self.window.show_error(error, "Nothing was restored"))

        dialogs.ask(self.window, "Restore this backup?",
                    f"This changes {amount(files, settings)}. How things are now is backed up "
                    "first, so you can undo it.", [("restore", "Restore", "suggested")], answered)

    def export(self) -> None:
        store, name = self.window.engine.backups, self.backup.id
        dialogs.choose_target(self.window, "Export backup", f"onigiri-backup-{name}.tar.gz", lambda path: self.window.jobs.change(
            "Exporting the backup", lambda: store.export(name, path),
            lambda made: self.window.toast(f"Exported to {self.window.ctx.tilde(made)}. Look through it before you share it.")))

    def delete(self) -> None:
        store, name = self.window.engine.backups, self.backup.id

        def answered(_: str) -> None:
            self.close()
            self.window.jobs.change("Deleting the backup", lambda: store.delete(name), lambda _: self._deleted())

        dialogs.ask(self.window, "Delete this backup?", "It is gone for good. Your configs stay as they are.",
                    [("delete", "Delete", "destructive")], answered)

    def _deleted(self) -> None:
        self.page.load()
        self.window.toast("Deleted.")
