"""The window. The first part needs no GTK. In the second, real windows are driven on a private broadway display, each in a
process and a throwaway home of its own: buttons are pressed, and then the files are looked at."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from onigiri import keys, schema
from onigiri.errors import ConflictError, OnigiriError, ThemeError
from onigiri.gui import desk, hotkeys, xcursor
from onigiri.gui.pages import PAGES, find
from onigiri.gui.state import Editor
from onigiri.gui.work import Jobs
from onigiri.theme import REQUIRED


# ---- the editor
class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def editor(ctx, clock):
    return Editor(ctx, "ume", clock)


def test_a_dragged_slider_is_one_step_back(editor, clock):
    for gap in range(5, 25):
        editor.set("niri.gaps", gap)
        clock.now += 0.05
    clock.now += 5
    editor.set("niri.gaps", 3)
    assert (editor.get("niri.gaps"), editor.undo_label) == (3, schema.field("niri.gaps").label)
    editor.undo()
    assert editor.get("niri.gaps") == 24
    editor.undo()
    assert not editor.is_set("niri.gaps") and not editor.dirty and not editor.can_undo
    editor.redo()
    editor.redo()
    assert editor.get("niri.gaps") == 3 and editor.dirty and not editor.can_redo


def test_wrong_values_change_nothing(editor):
    before = editor.theme
    for key, value in (("colors.accent", "reddish"), ("niri.gaps", 100000), ("terminal.cursor", "blob")):
        with pytest.raises(ThemeError):
            editor.set(key, value)
    assert editor.theme is before and not editor.can_undo


def test_back_to_automatic(editor, clock):
    key = next(key for key in ("colors.accent_text", "terminal.selection_bg", "terminal.cursor") if not editor.is_set(key))
    derived = editor.get(key)
    editor.set(key, "#123456")
    clock.now += 5
    editor.unset(key)
    assert editor.get(key) == derived and not editor.dirty


def test_saving_a_bundled_theme_makes_your_own_copy(editor, ctx):
    assert editor.theme.builtin
    editor.set("niri.gaps", 7)
    editor.set_skip("kitty", True)
    editor.save()
    assert not editor.dirty and not editor.theme.builtin
    again = Editor(ctx, "ume").theme
    assert again.get("niri.gaps") == 7 and tuple(again.skip) == ("kitty",)
    assert editor.can_undo, "saving is no reason to lose the steps"
    editor.undo()
    assert editor.dirty


def test_somebody_elses_edit_is_never_overwritten_in_silence(editor, ctx):
    editor.set("niri.gaps", 7)
    editor.save()
    other = Editor(ctx, "ume")
    other.set("niri.gaps", 30)
    other.save()
    editor.set("niri.gaps", 8)
    assert editor.changed_elsewhere
    with pytest.raises(ConflictError):
        editor.save()
    assert Editor(ctx, "ume").get("niri.gaps") == 30
    editor.save(overwrite=True)
    assert Editor(ctx, "ume").get("niri.gaps") == 8


def test_what_differs_from_the_saved_theme(editor):
    assert editor.difference() is None
    before = editor.get("colors.accent")
    editor.set("colors.accent", "#5b8def")
    assert editor.difference() == ("colors.accent", before, "#5b8def")


def test_listeners(editor):
    told = []
    stop = editor.listen(lambda: told.append(editor.get("niri.gaps")))
    editor.set("niri.gaps", 9)
    stop()
    editor.set("niri.gaps", 10)
    assert told == [9]


# ---- background work
class Loop:
    """Stands in for GTK's main loop."""

    def __init__(self):
        self.tasks, self.ready = [], threading.Condition()

    def post(self, task) -> None:
        with self.ready:
            self.tasks.append(task)
            self.ready.notify()

    def step(self) -> None:
        with self.ready:
            assert self.ready.wait_for(lambda: self.tasks, 5)
            task = self.tasks.pop(0)
        task()


def test_only_the_newest_look_counts():
    loop, errors, seen, gate = Loop(), [], [], threading.Event()
    jobs = Jobs(loop.post, errors.append)
    jobs.look("a", lambda: gate.wait(5) and 1, seen.append)
    for number in range(2, 9):
        jobs.look("a", lambda number=number: number, seen.append)
    gate.set()
    loop.step()
    loop.step()
    assert seen == [8] and not errors and not loop.tasks


def test_forgotten_looks_and_errors():
    loop, errors, seen = Loop(), [], []
    jobs = Jobs(loop.post, errors.append)
    jobs.look("a", lambda: 1, seen.append)
    jobs.forget("a")
    loop.step()
    jobs.look("b", lambda: 1 // 0, seen.append)
    loop.step()
    assert not seen and isinstance(errors[0], ZeroDivisionError)
    jobs.look("a", lambda: 2, seen.append)
    loop.step()
    assert seen == [2]


def test_one_change_at_a_time():
    loop, seen, gate = Loop(), [], threading.Event()
    jobs = Jobs(loop.post, seen.append)
    assert jobs.change("one", lambda: gate.wait(5), seen.append) and jobs.changing == "one"
    assert not jobs.change("two", lambda: 2, seen.append)
    gate.set()
    loop.step()
    assert seen == [True] and not jobs.changing


# ---- the desk
def test_readable_in_words(theme):
    assert desk.readable("colors.text", theme) == "good"
    faint = theme.with_values({"colors.text": "#1a1a1e"})
    assert desk.readable("colors.text", faint) == "unreadable"


def test_the_desk_is_read_from_the_niri_config(ctx, home):
    (home / ".config/niri").mkdir()
    (home / ".config/niri/config.kdl").write_text("layout { gaps 23; border { width 5; }; }\n")
    found = desk.look_around(ctx)
    assert found["niri.gaps"] == 23
    assert set(desk.USUAL) <= set(found)


# ---- cursors
def cursor_file(*sizes: int) -> bytes:
    chunks, toc, at = b"", b"", 16 + 12 * len(sizes)
    for size in sizes:
        chunk = struct.pack("<9I", 36, 0xFFFD0002, size, 1, size, size, 1, 2, 50) + bytes([size]) * (size * size * 4)
        toc += struct.pack("<3I", 0xFFFD0002, size, at + len(chunks))
        chunks += chunk
    return struct.pack("<4I", 0x72756358, 16, 0x10000, len(sizes)) + toc + chunks


def test_the_cursor_that_fits_best():
    picture = xcursor.parse(cursor_file(24, 32, 48), 30)
    assert (picture.width, picture.height, picture.hot, len(picture.data)) == (32, 32, (1, 2), 4096)


@pytest.mark.parametrize("data", [b"", b"Xcur", cursor_file(24)[:200],
                                  cursor_file(24).replace(struct.pack("<I", 24), b"\xff" * 4),
                                  struct.pack("<4I", 0x72756358, 16, 0x10000, 2**31)])
def test_damaged_cursors_are_no_problem(data):
    assert xcursor.parse(data, 24) is None


# ---- hotkeys
@pytest.mark.parametrize("command, action", [
    ("firefox --private-window", 'spawn "firefox" "--private-window"'),
    ("notify-send 'a | b'", 'spawn "notify-send" "a | b"'),
    ("pkill fuzzel || fuzzel", 'spawn-sh "pkill fuzzel || fuzzel"'),
    ("grim ~/a.png", 'spawn-sh "grim ~/a.png"'),
    ("LANG=C foot", 'spawn-sh "LANG=C foot"'),
    ('echo "$HOME"', 'spawn-sh "echo \\"$HOME\\""')])
def test_commands_become_actions(command, action):
    made = hotkeys.action_for(command)
    assert made == action
    assert hotkeys.action_for(hotkeys.command_of(made)) == made


@pytest.mark.parametrize("command", ["", "  ", "echo 'open"])
def test_commands_that_are_not_complete(command):
    with pytest.raises(ThemeError):
        hotkeys.action_for(command)


def test_niri_actions_with_arguments():
    assert hotkeys.niri_action("focus-workspace", "3") == "focus-workspace 3"
    assert hotkeys.niri_action("focus-workspace", "chat") == 'focus-workspace "chat"'
    assert hotkeys.niri_action("set-column-width", "800") == 'set-column-width "800"'
    assert hotkeys.niri_action("screenshot", "", "screenshot show-pointer=false") == "screenshot show-pointer=false"
    for name, argument in (("focus-workspace", ""), ("focus-column", "x"), ("set-column-width", "wide"), ("switch-layout", "no")):
        with pytest.raises(ThemeError):
            hotkeys.niri_action(name, argument)


def test_every_action_can_be_chosen_and_filled_in():
    names = [name for name in keys.ACTIONS if name not in ("spawn", "spawn-sh")]
    assert len({hotkeys.label(name) for name in names}) == len(names), "two actions would look the same in the list"
    assert {keys.ACTIONS[name].args for name in names} - {""} <= set(hotkeys.ARGUMENTS)


def test_a_key_press_is_what_niri_compares():
    letters = [(0, 0, 0x71, "q"), (0, 1, 0x51, "Q")]
    assert hotkeys.pressed(letters, 0, ["Super", "Shift"], "Super") == "Mod+Shift+q"
    assert hotkeys.pressed(letters, 0, ["Super", "Alt"], "Alt") == "Super+Mod+q"
    russian = [(0, 0, 0x6CA, "Cyrillic_shorti"), (1, 0, 0x71, "q")]
    assert hotkeys.pressed(russian, 0, ["Super"], "Super") == "Mod+q"
    assert hotkeys.pressed([(0, 0, 0x31, "1"), (0, 1, 0x21, "exclam")], 0, ["Super", "Shift"], "Super") == "Mod+Shift+1"
    assert hotkeys.pressed([], 0, ["Super"], "Super") == ""


def test_keys_as_they_are_labelled():
    assert hotkeys.caps("Mod+ALT+Return") == ["Super", "Alt", "Enter"]
    assert hotkeys.caps("Ctrl+XF86TouchpadToggle") == ["Ctrl", "Touchpad toggle"]


@pytest.fixture
def niri(home):
    folder = home / ".config/niri"
    folder.mkdir()
    (folder / "config.kdl").write_text('binds {\n    Mod+T { spawn "kitty"; }\n    Mod+Q { close-window; }\n}\n')
    return folder


def test_changing_hotkeys_can_be_taken_back(ctx, niri):
    store = keys.KeyStore(ctx)
    store.set("Mod+T", 'spawn "foot"')
    back = hotkeys.change(ctx, {"Super+T": "close-window", "Mod+N": 'spawn "nautilus"'})
    assert store.load() == {"Super+T": "close-window", "Mod+N": 'spawn "nautilus"'}
    hotkeys.change(ctx, back)
    assert store.load() == {"Mod+T": 'spawn "foot"'}


def test_a_wrong_hotkey_changes_none(ctx, niri):
    with pytest.raises(OnigiriError):
        hotkeys.change(ctx, {"Mod+N": 'spawn "a"', "Mod+M": "explode"})
    assert keys.KeyStore(ctx).load() == {}


def test_hotkeys_wait_until_they_are_applied(ctx, niri, theme):
    assert not hotkeys.read(ctx, theme, None).waiting
    hotkeys.change(ctx, {"Mod+T": 'spawn "foot"'})
    found = hotkeys.read(ctx, theme, None)
    assert found.waiting and "Mod+T" in found.below and "Mod+N" not in found.below
    keys.own_file(ctx).write_text("binds {\n" + "".join(f"  {keys.to_kdl(b)}\n" for b in keys.overrides(ctx, None)) + "}\n")
    assert not hotkeys.read(ctx, theme, None).waiting


# ---- the sources
SOURCES = sorted((ROOT / "onigiri/gui").rglob("*.py"))


def test_pages_have_names():
    assert find("doctor").id == "checkup" and find("claude").id == "apps"
    with pytest.raises(OnigiriError):
        find("nothing")
    names = [name for entry in PAGES for name in (entry.id, *entry.aliases)]
    assert len(names) == len(set(names))


def test_names_of_themes_are_never_read_as_markup():
    for path in SOURCES:
        text = path.read_text()
        assert not re.search(r"use_markup=True|set_markup\(|parse_markup|title-markup", text), path.name
        rows = re.findall(r"Adw\.(?:ExpanderRow|ActionRow)\(\S", text)
        assert not rows or path.name == "dialogs.py", f"{path.name}: use dialogs.row and dialogs.fold, they never read markup"


def test_the_editor_and_its_helpers_do_without_gtk():
    code = ("import sys\nfrom onigiri.gui import desk, hotkeys, state, work, xcursor\nfrom onigiri.gui import pages\n"
            "assert 'gi.repository.Gtk' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True, env={**os.environ, "PYTHONPATH": str(ROOT)})


# ==== real windows ====
class Driver:
    """What a person does: look for a button by its words and press it."""

    def __init__(self, window):
        self.window, self.ctx = window, window.ctx
        self.home = window.ctx.home

    @staticmethod
    def widgets(root):
        stack = [root]
        while stack:
            widget = stack.pop()
            yield widget
            child = widget.get_last_child()
            while child:
                stack.append(child)
                child = child.get_prev_sibling()

    def texts(self, root=None) -> str:
        from gi.repository import Gtk

        found = [w.get_label() for w in self.widgets(root or self.window) if isinstance(w, Gtk.Label) and w.get_mapped()]
        return "\n".join(found)

    def button(self, words: str, root=None):
        from gi.repository import Gtk

        for widget in self.widgets(root or self.window):
            if isinstance(widget, Gtk.Button) and widget.get_mapped():
                said = {widget.get_label(), widget.get_tooltip_text()}
                child = widget.get_child()
                if child and child.find_property("label"):
                    said.add(child.get_property("label"))
                if words in said:
                    return widget
        return None

    def press(self, words: str, root=None) -> None:
        button = self.button(words, root)
        assert button, f"there is no button {words!r} in:\n{self.texts(root)}"
        assert button.is_sensitive(), f"{words!r} cannot be pressed"
        button.emit("clicked")

    @property
    def dialog(self):
        return self.window.get_visible_dialog()

    def idle(self) -> bool:
        if self.dialog and not self.texts(self.dialog):  # not on the screen yet
            return False
        return not self.window.jobs._running and not self.window.jobs.changing

    def shows(self, text: str):
        return lambda: text in self.texts()

    def closed(self) -> bool:
        return self.dialog is None

    def toast(self) -> str:
        """The words of all notices that are up."""
        from gi.repository import Adw

        return " / ".join(self.texts(w) for w in self.widgets(self.window) if type(w).__name__ == "AdwToastWidget" or
                          isinstance(w, Adw.ToastOverlay))


def every_page(d):
    """All pages open, every setting has a row somewhere, every row can be switched on and taken back."""
    from gi.repository import Gdk, Gtk

    window, shown = d.window, set()
    for entry in PAGES:
        window.go(entry.id)
        yield d.idle
        rows = window.page.rows
        shown |= {row.field.key for row in rows}
        minimum = window.page.widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        assert minimum <= 360, f"{entry.id} needs {minimum} pixels"
        for row in rows:
            before = window.editor.theme
            kind = row.field.kind
            if kind in ("int", "float"):
                row.control.adjustment.set_value(row.control.adjustment.get_upper())
            elif kind == "bool":
                row.control.widget.set_active(not row.control.widget.get_active())
            elif kind == "enum":
                row.control.widget.set_selected(len(row.field.choices) - 1)
            elif kind == "color":
                row.control.changed("#c0ffee")
            elif kind == "line" or type(row.control).__name__ == "TextControl":
                row.control.widget.set_text("Hello 1")
            elif kind == "list":
                row.control.widget.set_text(", ".join(row.field.choices[:2]) or "Baking, Boiling")
            else:
                continue
            assert row.is_set, f"{row.field.key} was not set"
            assert row.control.widget.get_visible()
            assert row._reset.get_visible() or row.field.key in REQUIRED
            window.editor.undo()
            while window.editor.can_undo:
                window.editor.undo()
            assert window.editor.theme.values == before.values
    window.go("colors")
    window.page._set("terminal.color3", "#c0ffee")
    assert window.editor.get("terminal.color3") == "#c0ffee"
    shown |= {f"terminal.color{i}" for i in range(len(window.page._grid))}
    missing = set(schema.fields()) - shown - {"keys.binds", "wallpaper.path"}
    assert not missing, f"no page has a row for {sorted(missing)}"
    icons = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    used = {name for path in SOURCES for name in re.findall(r'"([a-z][a-z0-9-]+-symbolic)"', path.read_text())}
    assert used and not [name for name in used if not icons.has_icon(name)]


def narrow(d):
    """At the smallest size nothing is wider than the window, and everything can still be reached."""
    from gi.repository import Gtk

    window = d.window

    def wide(page) -> list:
        """Buttons that stick out, right after a page was opened also the ones that have no place yet."""
        buttons = [w for w in d.widgets(page) if isinstance(w, Gtk.Button) and w.get_mapped()]
        places = [button.compute_bounds(window) for button in buttons]
        return [p for found, p in places if not found or p.get_x() < -1 or p.get_x() + p.get_width() > 361 or p.get_width() < 1]

    window.set_default_size(360, 640)
    yield lambda: window.get_width() == 360 and window._views.get_layout_name() == "above" and window._low.get_mapped()
    assert window._split.get_collapsed() and not window._apply.get_mapped()
    for entry in PAGES:
        window.go(entry.id)
        yield lambda: d.idle() and window.page.widget.get_mapped() and not wide(window.page.widget)
    window.activate_action("win.preview", None)
    yield lambda: not window._fold.get_child_revealed()


def apply_and_undo(d):
    """The way everybody takes: change something, look at the review, apply, take it back."""
    window = d.window
    kitty = d.home / ".config/kitty/kitty.conf"
    before = kitty.read_bytes()
    window.go("colors")
    window.page.rows[2].control.changed("#5b8def")
    assert "Not saved yet" in d.texts() and window.editor.dirty
    window.go("windows")
    d.press("Review and apply")
    yield d.shows("Ume changes")
    assert kitty.read_bytes() == before and not window.engine.state()["history"], "looking must not change anything"
    review = d.dialog
    review.leave_out("btop", True)
    yield lambda: d.idle() and "Left out this time" in d.texts()
    d.press("Apply", review)
    yield lambda: d.closed() and d.idle()
    assert "Ume applied." in d.toast()
    assert kitty.read_bytes() != before and not window.editor.dirty and window.current == "ume"
    colors = (d.home / ".config/kitty").rglob("*onigiri*")
    assert any("5b8def" in path.read_text() for path in colors)
    assert not [path for path in (d.home / ".config/btop").rglob("*onigiri*")]
    d.press("Undo", window.toasts)
    yield d.shows("Undone. Your desktop is as it was before.")
    yield d.idle
    assert kitty.read_bytes() == before and not window.engine.state()["history"]


def undo_after_your_own_edit(d):
    """Files that were edited since are not thrown away without asking."""
    window = d.window
    window.review()
    yield d.shows("Ume changes")
    d.press("Apply", d.dialog)
    yield lambda: d.closed() and d.idle()
    kitty = d.home / ".config/kitty/kitty.conf"
    kitty.write_text(kitty.read_text() + "\n# mine\n")
    window.undo_apply()
    yield d.shows("Undo anyway?")
    assert "# mine" in kitty.read_text()
    d.press("Undo anyway", d.dialog)
    yield d.shows("Undone.")
    yield d.idle
    assert "# mine" not in kitty.read_text()


def what_was_shown_is_what_is_applied(d):
    """If a file changes while the review is open, it is shown again instead of applied."""
    window = d.window
    window.review()
    yield d.shows("Ume changes")
    kitty = d.home / ".config/kitty/kitty.conf"
    kitty.write_text(kitty.read_text() + "\n# mine\n")
    d.press("Apply", d.dialog)
    yield d.shows("Something changed since you opened this.")
    assert not window.engine.state()["history"]
    yield lambda: d.idle() and d.button("Apply", d.dialog).is_sensitive()
    d.press("Apply", d.dialog)
    yield lambda: d.closed() and d.idle()
    assert "# mine" in kitty.read_text() and window.engine.state()["theme"] == "ume"


def themes(d):
    """Make, name, share and delete themes. Names and descriptions are only ever text."""
    from gi.repository import GLib
    from onigiri import share
    from onigiri.theme import Library, dump

    window, library = d.window, Library(d.ctx)
    act = lambda name, slug: window.activate_action(f"theme.{name}", GLib.Variant("s", slug))  # noqa: E731
    window.go("themes")
    yield lambda: d.idle() and len(window.page.cards) >= 13
    act("duplicate", "nori")
    yield d.shows("Duplicate theme")
    entry = next(w for w in d.widgets(d.dialog) if type(w).__name__ == "EntryRow")
    entry.set_text("Nori")
    d.press("Duplicate", d.dialog)
    yield lambda: d.dialog and "already" in d.texts(d.dialog)
    entry = next(w for w in d.widgets(d.dialog) if type(w).__name__ == "EntryRow")
    entry.set_text("Night <b>rice</b> & more")
    d.press("Duplicate", d.dialog)
    yield lambda: window.editor.theme.name == "Night <b>rice</b> & more" and d.idle() and d.closed()
    slug = window.editor.theme.slug
    assert "Night <b>rice</b> & more" in d.texts() and window.page.cards[slug].preview.regions is not None

    act("rename", slug)
    yield d.shows("Rename theme")
    next(w for w in d.widgets(d.dialog) if type(w).__name__ == "EntryRow").set_text("Plain")
    d.press("Rename", d.dialog)
    yield lambda: library.load(slug).name == "Plain" and window.editor.theme.name == "Plain" and d.idle()

    binds = {"Mod+Shift+T": 'spawn "rm" "-rf"', "Mod+G": "toggle-overview"}
    evil = library.load("shio").with_values({"keys.binds": binds})
    file = d.home / "evil.toml"
    file.write_text(dump(evil).replace('name = "Shio"',
                                       'name = "<i>Shio</i>"\nauthor = "Me & <b>you</b>"') + '\n[noise]\nloud = true\n')
    window.page.import_file(file)
    yield lambda: d.dialog and d.idle() and "Hotkeys that start programs" in d.texts(d.dialog)
    text = d.texts(d.dialog)
    assert "Me & <b>you</b>" in text and 'spawn "rm" "-rf"' in text and "1 hotkey" in text and "Left out" in text, text
    next(w for w in d.widgets(d.dialog) if type(w).__name__ == "EntryRow").set_text("Shared")
    d.press("Import", d.dialog)
    yield lambda: d.closed() and d.idle() and window.editor.theme.name == "Shared"
    assert window.editor.get("keys.binds") == {"Mod+G": "toggle-overview"}
    share.export_theme(d.ctx, window.editor.theme.slug, d.home / "out.onigiri")

    from onigiri.gui.pages.themes import FromPicture

    dialog = FromPicture(window.page, d.home / "Pictures/evening.png")
    yield lambda: d.idle() and dialog.theme is not None
    dark = dialog.theme
    dialog._mode.set_selected(2)
    yield lambda: d.idle() and dialog.theme is not dark
    assert dialog.theme.mode == "light"
    d.press("Create theme", dialog)
    yield lambda: d.closed() and d.idle() and window.editor.theme.name == "Evening"
    assert window.editor.theme.wallpaper().is_file()

    act("delete", slug)
    yield d.shows("Delete Plain?")
    d.press("Delete", d.dialog)
    yield lambda: d.idle() and slug not in library.slugs()
    (d.ctx.user_themes / "broken").mkdir()
    (d.ctx.user_themes / "broken/theme.toml").write_text("name = ")
    window.page.load()
    yield d.shows("Cannot be loaded")


def hotkey_override(d):
    """Find a hotkey, give it something else to do, apply it, and go back."""
    window = d.window
    window.go("keys")
    yield lambda: d.idle() and window.page.found.binds
    page, store = window.page, keys.KeyStore(d.ctx)
    page._search.set_text("launcher")
    page._filter()
    visible = [bind.combo for _, rows in page._parts for row, bind in rows if row.get_visible()]
    assert visible == ["Mod+D"]
    dialog = page.edit(next(b for b in page.found.binds if b.combo == "Mod+D"))
    yield d.idle
    dialog.command.set_text("rofi -show 'drun")
    yield lambda: "quote" in d.texts(dialog)
    assert not dialog.button.is_sensitive()
    dialog.command.set_text("rofi -show drun")
    d.press("Save", dialog)
    yield lambda: d.closed() and d.idle()
    assert store.load() == {"Mod+D": 'spawn "rofi" "-show" "drun"'}
    page._search.set_text("")
    page._filter()
    yield d.shows("Not in use yet")
    d.press("Apply hotkeys")
    yield d.shows("Hotkeys come with a theme")
    d.press("Review Ume", d.dialog)
    yield lambda: d.dialog and "Ume changes" in d.texts(d.dialog) and d.idle()
    d.press("Apply", d.dialog)
    yield lambda: d.closed() and d.idle()
    assert '"rofi" "-show" "drun"' in keys.own_file(d.ctx).read_text()
    yield lambda: not page._due.get_visible()

    dialog = page.edit(None)
    yield d.idle
    dialog.typed.set_text("t")
    yield lambda: "alone" in d.texts(dialog)
    dialog.start_capture()
    dialog.take("Mod+Return")
    yield lambda: "These keys are in use: Terminal: kitty" in d.texts(dialog)
    dialog.mode.set_selected(1)
    dialog._chosen("focus-workspace", "")
    assert not dialog.button.is_sensitive()
    dialog.argument.set_text("4")
    d.press("Save", dialog)
    yield lambda: d.closed() and d.idle()
    assert store.load()["Mod+Return"] == "focus-workspace 4"
    d.press("Undo", window.toasts)
    yield d.idle
    assert "Mod+Return" not in store.load()

    dialog = page.edit(next(b for b in page.found.binds if b.combo == "Mod+q"))  # another key for the same thing
    yield d.idle
    dialog.typed.set_text("Mod+Shift+C")
    d.press("Save", dialog)
    yield lambda: d.closed() and d.idle()
    assert store.load()["Mod+Shift+C"] == "close-window" and store.load()["Mod+Q"] == keys.DISABLED
    kitty = d.home / ".config/kitty/kitty.conf"
    kitty.write_text(kitty.read_text() + "\n# mine\n")
    window.editor.set("niri.gaps", 1)
    d.press("Apply hotkeys")  # now only niri, and without the edit that is not saved
    yield lambda: d.dialog and "Ume changes 1 app" in d.texts(d.dialog) and d.idle()
    d.press("Apply", d.dialog)
    yield lambda: d.closed() and d.idle()
    assert "Mod+Shift+C" in keys.own_file(d.ctx).read_text() and "gaps 1\n" not in keys.own_file(d.ctx).read_text()
    assert window.editor.get("niri.gaps") == 1 and window.editor.dirty
    window.editor.undo()
    dialog = page.edit(next(b for b in page.found.binds if b.origin == "you" and b.combo.lower() == "mod+q"))
    yield d.idle
    d.press("Back to the original", dialog)
    yield lambda: d.closed() and d.idle()
    assert "Mod+Q" not in store.load()

    dialog = page.edit(None)  # one for this theme alone, which is an edit like any other
    yield d.idle
    dialog.typed.set_text("Mod+Y")
    dialog.command.set_text("foot")
    dialog.where.set_selected(1)
    d.press("Save", dialog)
    yield lambda: d.closed() and d.idle()
    assert window.editor.get("keys.binds") == {"Mod+Y": 'spawn "foot"'} and "Mod+Y" not in store.load() and window.editor.dirty
    dialog = page.edit(next(b for b in page.found.binds if b.combo == "Mod+Shift+C"))  # yours becomes one of the theme
    yield d.idle
    dialog.where.set_selected(1)
    d.press("Save", dialog)
    yield lambda: d.closed() and d.idle()
    assert "Mod+Shift+C" not in store.load() and window.editor.get("keys.binds")["Mod+Shift+C"] == "close-window"
    d.press("Undo")
    yield d.idle
    assert store.load()["Mod+Shift+C"] == "close-window" and "Mod+Shift+C" not in window.editor.get("keys.binds")


def backups(d):
    """Back up, break something, compare, restore, move and delete."""
    window = d.window
    window.go("backups")
    yield d.shows("No backups yet")
    page, look = window.page, d.home / ".config/niri/cfg/look.kdl"
    page._note.set_text("Before <b>it</b>")
    d.press("Back up now")
    yield lambda: d.idle() and "Before <b>it</b>" in d.texts()
    made = window.engine.backups.list()[0]
    assert made.kind == "manual" and made.note == "Before <b>it</b>"
    before = look.read_text()
    look.write_text(before.replace("gaps", "// gaps"))
    window.go("themes")
    window.go("backups")
    page.look(made)
    yield lambda: d.idle() and "look.kdl" in d.texts(d.dialog)
    dialog = d.dialog
    dialog._fold.set_enable_expansion(True)
    dialog._checks["kitty"].set_active(True)
    yield lambda: d.idle() and "Everything already is as in this backup." in d.texts(dialog)
    dialog._checks["niri"].set_active(True)
    yield lambda: d.idle() and "look.kdl" in d.texts(dialog)
    d.press("Restore", dialog)
    yield d.shows("Restore this backup?")
    assert look.read_text() != before
    d.press("Restore", d.dialog)
    yield lambda: d.idle() and look.read_text() == before
    yield d.shows("Restored.")

    store, file = window.engine.backups, d.home / "all.tar.gz"
    store.export(made.id, file)
    page.look(store.load(made.id))
    yield d.idle
    d.press("Delete", d.dialog)
    yield d.shows("Delete this backup?")
    d.press("Delete", d.dialog)
    yield lambda: d.idle() and made.id not in {b.id for b in store.list()}
    page.import_file(file)
    yield lambda: d.idle() and any(b.kind == "imported" for b in store.list())
    needed = window.engine.state()["history"][-1]["backup"]
    page.look(store.load(needed))
    yield d.idle
    assert not d.button("Delete", d.dialog).is_sensitive(), "this one is needed to undo the restore"
    d.dialog.force_close()
    d.press("Remove…")
    yield d.shows("Remove Onigiri from all configs?")
    d.press("Remove", d.dialog)
    yield lambda: d.idle() and "Onigiri was in none of them." in d.toast()
    d.press("Take it back")
    yield lambda: d.idle() and look.read_text() != before
    window.go("checkup")
    yield lambda: d.idle() and "themes load fine" in d.texts()


def boot(d):
    """Nothing starts by itself, nothing is installed without a check of exactly this look, and danger is hard to miss."""
    from onigiri.errors import BootError

    window, log = d.window, d.ctx.runner.log
    asked = lambda: [entry[2] for entry in log if entry[0] == "pkexec"]  # noqa: E731
    window.go("boot")
    page = window.page
    yield lambda: d.idle() and page.film.frames and page._menu.get_paintable()
    page._looked(({"menu": None, "splash": None}, None))  # as on a computer that has everything
    assert not asked() and not page._install.is_sensitive()
    page.install()
    assert d.closed(), "without a check there is nothing to install"
    d.press("Check")
    yield d.shows("All checks passed")
    assert asked() == ["check"] and page._install.is_sensitive()
    window.editor.set("boot.splash_style", "ring")
    assert not page._install.is_sensitive(), "another look needs another check"
    window.editor.undo()
    assert page._install.is_sensitive()
    d.press("Install…")
    yield d.shows("Change how this computer boots?")
    assert "boot entries stay untouched" in d.texts(d.dialog) and asked() == ["check"]
    d.press("Cancel", d.dialog)
    yield d.closed
    assert asked() == ["check"]
    d.press("Install…")
    yield d.shows("Change how this computer boots?")
    d.press("Install", d.dialog)
    yield d.shows("Installed")
    assert asked() == ["check", "install"]
    page.show_status({"splash": {"all_kernels": True, "kernels": [{"name": "lts"}]}, "damaged": [], "backups": [{"id": "b1"}]})
    d.press("Install for all…")
    yield d.shows("Give all kernels the new splash?")
    d.press("Install for all", d.dialog)
    yield d.shows("Installed for all kernels")
    assert asked() == ["check", "install", "install"]

    error = BootError("DO NOT RESTART YET: the boot image is damaged", "Press Undo.")
    error.safe_to_restart = False
    page.trouble(error, True)
    yield d.shows("Do not restart your computer yet")
    d.dialog.force_close()
    window.go("colors")
    assert window._banner.get_revealed() and window._banner.get_title() == "Do not restart your computer yet"
    window.close()
    yield d.shows("Close anyway")
    d.press("Cancel", d.dialog)
    window.go("boot")
    yield d.idle
    page.undo()
    yield d.shows("Bring back the boot look from before Onigiri?")
    d.press("Bring it back", d.dialog)
    yield d.shows("The old look is back")
    assert not window.danger and not page._danger.get_visible() and asked()[-1] == "undo"
    error = BootError("the password was not given, so nothing was changed")
    error.safe_to_restart = True
    page.trouble(error, True)
    yield d.shows("Nothing was changed")
    assert not window.danger
    d.dialog.force_close()

    def broken(*_):
        raise RuntimeError("the picture is broken")

    page._run("Installing", lambda boot, request: request, print, broken, True)  # it never got as far as the helper
    yield d.shows("Something unexpected went wrong")
    assert not window.danger
    d.dialog.force_close()
    page._run("Installing", broken, print, changes=True)
    yield d.shows("it is not clear how this ended")
    d.dialog.force_close()
    assert window.danger
    fine = {"damaged": [], "interrupted": False, "busy": False, "menu": {"problem": None, "look": "onigiri"},
            "splash": {"problem": None, "kernels": [{"name": "linux", "healthy": True}]}}
    for less in ({"interrupted": True}, {"menu": {"problem": "the boot partition was not found"}}, {"menu": {}}, {"busy": True},
                 {"splash": {"kernels": []}}, {"splash": {"kernels": [{"name": "linux", "healthy": False}]}},
                 {"splash": {"kernels": [{"name": "linux"}]}}, {"damaged": None}):
        page.show_status(fine | less)
        assert window.danger, f"{less} does not show that the computer starts"
    page.show_status(fine)
    assert not window.danger and not page._danger.get_visible()
    from onigiri.boot.client import _not_started

    page.trouble(BootError("the helper stopped without an answer"), True)  # nobody knows, so better be careful
    assert window.danger
    page.show_status(fine)
    page.trouble(_not_started("pkexec is not installed, so nobody can ask for your password"), True)  # never got that far
    yield d.shows("Nothing was changed")
    assert not window.danger


def somebody_else(d):
    """The command line works on the same files at the same time."""
    from onigiri.theme import Library

    window, library = d.window, Library(d.ctx)
    library.save(library.load("ume").with_values({"niri.gaps": 31}))
    window.look_at_disk()
    yield lambda: window.editor.get("niri.gaps") == 31
    window.editor.set("niri.gaps", 5)
    library.save(library.load("ume").with_values({"niri.gaps": 32}))
    yield lambda: window._banner.get_revealed()  # noticed by itself
    assert window.editor.get("niri.gaps") == 5 and "changed by another program" in window._banner.get_title()
    window.activate_action("win.save", None)
    yield lambda: d.dialog and "changed by another program" in d.texts(d.dialog)
    assert library.load("ume").get("niri.gaps") == 32
    d.press("Overwrite with mine", d.dialog)
    yield lambda: library.load("ume").get("niri.gaps") == 5
    yield d.closed
    window.editor.set("niri.gaps", 6)
    window.close()
    yield d.shows("Save your edits first?")
    d.press("Cancel", d.dialog)
    yield d.closed
    window.go("themes")
    yield lambda: d.idle() and window.page.cards["ume"].theme.get("niri.gaps") == 5
    accent = window.editor.get("colors.accent")
    window.editor.set("colors.accent", "#00ff00")
    assert "#00ff00" in str(window.page.cards["ume"].preview._look.theme.values)
    window.activate_action("win.search", None)
    window.go("themes")
    window.open_theme("nori")
    yield d.shows("Save your edits first?")
    window.activate_action("win.undo", None)
    assert window.editor.get("colors.accent") == "#00ff00", "nothing changes behind a dialog"
    d.press("Do not save", d.dialog)
    yield lambda: window.editor.theme.slug == "nori"
    assert library.load("ume").get("niri.gaps") == 5
    assert window.page.cards["ume"].preview._look.theme.get("colors.accent") == accent, "the card shows the saved theme again"
    window.go("colors")
    window.editor.set("niri.gaps", 8)
    window.save()
    window.go("themes")
    yield lambda: d.idle() and not window.page.cards["nori"].theme.builtin  # it moved to your own themes


def mishaps(d):
    """Errors are told, and the window goes on working."""
    from gi.repository import GLib

    window = d.window

    def broken() -> bool:
        raise RuntimeError("<b>boom</b>")

    window.show_error(RuntimeError("<b>boom</b>"))
    yield d.shows("Something unexpected went wrong")
    d.press("Close", d.dialog)
    yield d.closed
    window.jobs.look("x", broken, print)
    yield d.shows("Something unexpected went wrong")
    d.dialog.force_close()
    (d.home / ".config/niri/config.kdl").write_text("binds { Mod+T {")
    window.go("keys")
    yield d.shows("The hotkeys cannot be read")
    window.engine.interrupted = lambda: True
    window.engine.recover = lambda: "An earlier change was cut off; everything is back as it was before it."
    window.read_state()
    assert window._banner.get_revealed()
    window.engine.interrupted = lambda: False
    window._banner.emit("button-clicked")
    yield d.shows("Everything is put back")
    yield d.idle
    assert not window._banner.get_revealed()
    window.open_theme("not-there")
    yield d.shows("This theme cannot be opened")
    assert window.editor.theme.slug == "ume"
    d.dialog.force_close()
    made = window.editor.library.create("Gone soon", window.editor.snapshot())
    window.open_theme(made.slug)
    window.editor.set("niri.gaps", 3)
    shutil.rmtree(made.folder)  # somebody deletes it while it has unsaved edits: they can still be given up
    window.settle(lambda: window.open_theme("ume"))
    yield d.shows("Save your edits first?")
    d.press("Do not save", d.dialog)
    yield lambda: d.closed() and window.editor.theme.slug == "ume"
    GLib.idle_add(lambda: False)


SCENARIOS = {f.__name__: f for f in (every_page, narrow, apply_and_undo, undo_after_your_own_edit,
                                     what_was_shown_is_what_is_applied, themes, hotkey_override, backups, boot, somebody_else,
                                     mishaps)}
STEP_SECONDS = 25


def play(name: str) -> int:
    """In the child process: run the application, and one scenario in it. A scenario yields what it waits for."""
    from gi.repository import GLib
    from onigiri.ctx import Ctx
    from onigiri.gui.app import App

    ctx = Ctx.from_env()
    assert ctx.sandbox and "onigiri-shot-" in str(ctx.home)
    app, outcome = App(ctx), {"code": 1}

    def finish(code: int) -> None:
        outcome["code"] = code
        window = app.get_active_window()
        if window:
            window.destroy()
        app.quit()

    def begin(_) -> None:
        window = app.get_active_window()
        window.get_settings().set_property("gtk-enable-animations", False)
        driver = Driver(window)
        steps = SCENARIOS[name](driver)
        waiting = {"for": driver.idle, "since": time.monotonic()}

        def step() -> bool:
            try:
                if not waiting["for"]():
                    late = time.monotonic() - waiting["since"] > STEP_SECONDS
                    assert not late, f"waited in vain at line {steps.gi_frame.f_lineno}:\n{driver.texts()}"
                    return True
                waiting.update({"for": next(steps), "since": time.monotonic()})
                return True
            except StopIteration:
                finish(0)
            except BaseException:
                traceback.print_exc()
                finish(1)
            return False

        GLib.timeout_add(15, step)

    app.connect_after("activate", begin)
    app.run([])
    return outcome["code"]


@cache
def shots():
    loader = SourceFileLoader("gui_shot", str(ROOT / "dev/gui-shot"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("gui_shot", loader))
    sys.dont_write_bytecode, before = True, sys.dont_write_bytecode
    loader.exec_module(module)
    sys.dont_write_bytecode = before
    return module


def stage(name: str) -> tuple[int, str]:
    tool = shots()
    with tempfile.TemporaryDirectory(prefix="onigiri-shot-") as temp:
        home = Path(temp)
        tool.make_home(home)
        env = tool.environment(home, 700 + os.getpid() % 5000 * 12 + list(SCENARIOS).index(name))
        server = tool.broadway(env, home)
        try:
            done = subprocess.run([sys.executable, __file__, name], env=env, capture_output=True, text=True, timeout=110)
        finally:
            server.terminate()
            server.wait()
    noise = "\n".join(line for line in done.stderr.splitlines() if line.strip() and "gdk_frame_timings" not in line)
    return done.returncode, f"{noise}\n{done.stdout}".strip()


@cache
def _missing() -> str:
    if not shutil.which("gtk4-broadwayd"):
        return "gtk4-broadwayd is not installed"
    probe = subprocess.run([sys.executable, "-c", "import gi; gi.require_version('Adw', '1'); from gi.repository import Adw"],
                           capture_output=True, text=True)
    return "GTK or libadwaita is not installed for Python" if probe.returncode else ""


def test_without_a_screen_the_reason_is_said(home):
    if _missing():
        pytest.skip(_missing())
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
    done = subprocess.run([sys.executable, "-m", "onigiri", "gui"], env={**env, "GDK_BACKEND": "x11", "PYTHONPATH": str(ROOT)},
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 1 and "there is no screen to open a window on" in done.stderr and "Traceback" not in done.stderr


@pytest.fixture(scope="module")
def played(request):
    """All that were asked for, side by side; each test then looks at its own."""
    if _missing():
        pytest.skip(_missing())
    names = [item.callspec.params["name"] for item in request.session.items if getattr(item, "originalname", "") == "test_window"]
    pool = ThreadPoolExecutor(max_workers=max(2, (os.cpu_count() or 4) // 2))
    yield {name: pool.submit(stage, name) for name in names}
    pool.shutdown(cancel_futures=True)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_window(played, name):
    code, noise = played[name].result()
    assert code == 0 and not noise, noise


if __name__ == "__main__":
    sys.exit(play(sys.argv[1]))
