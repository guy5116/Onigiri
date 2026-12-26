"""Backups: make one, look inside, compare with now, go back to it, take it elsewhere."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gtk

from onigiri.backup import Backup
from onigiri.engine import Back, Outcome
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page
from onigiri.gui.review import amount, change_rows
from onigiri.gui.rows import pretty
from onigiri.stage import FileChange, count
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
        self._needed = {step["backup"] for step in history}
        last = history[-1] if history else None
        self._last.set_subtitle(f"{_change(last['note'])}, {dialogs.when(last.get('time', 0))}" +
                                (". Undone, but not all of it" if last.get("waiting") else "") if last else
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
            self._place.append(dialogs.group("Before Onigiri", "Made before your first theme. It is never deleted automatically.",
                                             *(self._row(b) for b in before)))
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
        made = dialogs.row(_title(backup), f"{count(len(backup.held), 'file')}, {dialogs.size(backup.size)}, "
                                           f"{dialogs.when(backup.created)}{', imported' * (backup.kind == 'imported')}")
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
            self.window.toast(f"Backed up {count(len(made.held), 'file')} and {count(len(made.settings), 'setting')}.")
            self.window.tell_all("Left out of the backup", made.skipped)
            self.load()

        self.window.change("Backing up your configs", lambda: engine.backup_now(note), done)

    def choose_import(self) -> None:
        dialogs.choose_file(self.window, "Import a backup", dialogs.BACKUPS, self.import_file)

    def import_file(self, path: Path) -> None:
        store = self.window.engine.backups

        def done(made: Backup) -> None:
            self.load()
            self.window.toast("Imported. Compare it with now before you restore it.")

        self.window.change("Importing the backup", lambda: store.import_(path), done)

    def eject(self) -> None:
        engine = self.window.engine

        def done(outcome: Outcome) -> None:
            self.window.changed_desktop("Onigiri is out of your configs." if outcome.backup else "Onigiri was in none of them.",
                                        outcome, "When that is solved, remove Onigiri once more")

        dialogs.ask(self.window, "Remove Onigiri from all configs?",
                    "Your apps look as they did without it. Your themes and backups "
                    "stay, and you can undo this. The boot look has its own way back, on the page Boot.",
                    [("remove", "Remove", "destructive")],
                    lambda _: self.window.change("Removing Onigiri from your configs", engine.eject, done))

    # ---- for dev/gui-shot
    def shoot_look(self) -> None:
        def done(made: Backup) -> None:
            niri = self.window.ctx.config / "niri/cfg/look.kdl"
            niri.write_text(niri.read_text().replace("gaps 12", "gaps 30"))
            self.load()
            self.look(made)

        self.window.jobs.change("Backing up", lambda: self.window.engine.backup_now("Before the weekend"), done)


def _title(backup: Backup) -> str:
    """Your own note, or the engine's in words for people: "apply ume" -> "Before applying Ume"."""
    if backup.note == "before Onigiri":
        return "Your desktop as it was"
    what, _, more = backup.note.partition(" ")
    known = {"apply": f"Before applying {pretty(more)}", "undo": f"Before undoing: {_change(more)}",
             "restore": "Before restoring a backup", "eject": "Before removing Onigiri"} if backup.kind == "auto" else {}
    return dialogs.clean(known.get(what, backup.note), 120) or KINDS.get(backup.kind, "Backup")


def _change(note: str) -> str:
    """What was changed: "apply ume" -> "Applied Ume"."""
    what, _, more = note.partition(" ")
    known = {"apply": f"Applied {pretty(more)}", "restore": "Restored a backup", "eject": "Removed Onigiri from all configs"}
    return dialogs.clean(known.get(what, note), 120)


class Look(Adw.Dialog):
    """One backup: what restoring it would change right now, what is in it, and what can be done with it."""

    __gtype_name__ = "OnigiriBackup"

    def __init__(self, page: PAGE, backup: Backup, needed: bool):
        super().__init__(title="Backup", content_width=600, content_height=660)
        self.page, self.window, self.backup, self.needed = page, page.window, backup, needed
        self.only: list[str] | None = None
        self.back = Back()
        self._box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_start=14, margin_end=14, margin_top=4,
                            margin_bottom=18)
        self._box.append(dialogs.label(_title(backup), "title-2"))
        theme = f", while {dialogs.clean(pretty(backup.theme), 60)} was in use" if backup.theme else ""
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
        dialogs.let_go(self, self.window.jobs, "compare", "backup apps")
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

    def _compared(self, back: Back) -> None:
        self.back = back
        files, settings = back
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        if files or settings:
            self.button.set_sensitive(True)
            box.append(dialogs.group("Compared with now", f"Restoring changes {amount(files, settings)}. Lines with + "
                                     "come back, lines with - go away.", *change_rows(self.window, files, settings)))
        else:
            box.append(dialogs.group("Compared with now", "Everything already is as in this backup."))
        if back.left or back.notes:
            rows = [dialogs.row(dialogs.sentence(text)) for text in (*back.left, *back.notes)]
            for row in rows:
                row.set_title_lines(0)
            box.append(dialogs.group("What stays as it is now", "", *rows))
        self._difference.set_child(box)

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
        if only == self.only:
            return
        self.only = only
        if only == []:
            self.window.jobs.forget("compare")
            self.button.set_sensitive(False)
            self._difference.set_child(dialogs.group("Compared with now", "Choose at least one app."))
        else:
            self.compare()

    # ---- what is in it
    def _inside(self) -> Gtk.Widget:
        backup, ctx, store = self.backup, self.window.ctx, self.window.engine.backups
        fold = dialogs.fold("What is inside", f"{count(len(backup.held), 'file')}, {count(len(backup.settings), 'setting')}")

        def fill(*_: object) -> None:
            if not fold.get_expanded() or getattr(fold, "filled", False):
                return
            fold.filled = True
            lines = [ctx.tilde(store.path_of(e)) + ("" if e.sha256 else "  (did not exist)") for e in backup.entries]
            lines += [f"{key} = {'not set' if value is None else value}" for _, key, value in backup.settings]
            lines += [f"Left out: {text}" for text in backup.skipped]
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
        files, settings = self.back
        window, engine, name, only = self.window, self.window.engine, self.backup.id, self.only

        def answered(_: str) -> None:
            if window.change("Restoring the backup", lambda: engine.commit_restore(name, files, settings, only),
                             lambda outcome: window.changed_desktop("Restored.", outcome,
                                                                    "When that is solved, restore the backup once more"),
                             lambda error: window.show_error(error, "Nothing was restored")):
                self.close()

        care = self._programs(files)
        about = care or ("This backup was imported. Look at what it changes first.\n\n" if self.backup.kind == "imported" else "")
        dialogs.ask(self.window, "Restore this backup?",
                    f"{about}This changes {amount(files, settings)}. How things are now is backed up first, so you can undo it.",
                    [("restore", "Restore", "destructive" if care else "suggested")], answered, careful=bool(care))

    def _programs(self, files: Sequence[FileChange]) -> str:
        """Somebody else's configs can do more than look different."""
        if self.backup.kind != "imported":
            return ""
        store, wanted = self.window.engine.backups, {change.path for change in files}
        able = [store.path_of(entry) for entry in self.backup.held if store.can_run(entry)]
        names = [dialogs.clean(f"{path.parent.name[-30:]}/{path.name}", 70) for path in able if path in wanted]  # not just "config"
        if not names:
            return ""
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        return (f"This backup was imported, and some of its files can overwrite others or start programs: {', '.join(names[:3])}{more}. "
                "Restore it only if you trust whoever made it.\n\n")

    def export(self) -> None:
        window, store, name = self.window, self.window.engine.backups, self.backup.id
        dialogs.choose_target(window, "Export backup", f"onigiri-backup-{name}.tar.gz", lambda path: window.change(
            "Exporting the backup", lambda: store.export(name, path),
            lambda made: window.toast(f"Exported to {window.ctx.tilde(made)}. Look through it before you share it.")))

    def delete(self) -> None:
        page, window, name = self.page, self.window, self.backup.id

        def deleted(_: object) -> None:
            page.load()
            window.toast("Deleted.")

        def answered(_: str) -> None:
            if window.change("Deleting the backup", lambda: window.engine.backups.delete(name), deleted):
                self.close()

        dialogs.ask(self.window, "Delete this backup?", "It is gone for good. Your configs stay as they are.",
                    [("delete", "Delete", "destructive")], answered)
