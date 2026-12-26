"""Small dialogs and pieces that several pages use."""

from __future__ import annotations

import re
import time
import traceback
import unicodedata
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from onigiri.errors import OnigiriError
from onigiri.gui.work import Jobs

MAX_DIFF_LINES = 3000


def clean(text: str, limit: int = 400) -> str:
    """Names from themes and files are data: one line, nothing invisible, never too long for a label."""
    shown = "".join(" " if ch in "\n\t" else ch for ch in str(text) if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return shown if len(shown) <= limit else shown[:limit - 1] + "…"


@cache
def _names() -> frozenset[str]:
    """niri, kitty, fish: programs that are written in lower case, also at the start of a sentence."""
    from onigiri.targets import all_targets

    return frozenset(target.name for target in all_targets())


def sentence(text: str) -> str:
    """Messages of the engine start in lower case, because the command line puts them behind a sign."""
    text = clean(text, 1200)
    first = text[:1] if re.split(r"[^\w-]", text, maxsplit=1)[0] in _names() else text[:1].upper()
    return first + text[1:] + ("" if not text or text[-1] in ".!?…:" else ".")


def size(count: int) -> str:
    return GLib.format_size(count)


def when(stamp: float) -> str:
    """today 14:05, yesterday 09:12, 3 May 2026, 18:40"""
    then, now = time.localtime(stamp), time.localtime()
    clock = time.strftime("%H:%M", then)
    if then[:3] == now[:3]:
        return f"today {clock}"
    if then[:3] == time.localtime(time.time() - 86400)[:3]:
        return f"yesterday {clock}"
    return f"{then.tm_mday} {time.strftime('%B %Y', then)}, {clock}"


def label(text: str, *classes: str, wrap: bool = True, select: bool = False, xalign: float = 0) -> Gtk.Label:
    made = Gtk.Label(label=text, wrap=wrap, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=xalign, selectable=select,
                     use_markup=False)
    for name in classes:
        made.add_css_class(name)
    return made


def button(text: str = "", icon: str = "", tooltip: str = "", action: Callable[[], Any] | None = None,
           *classes: str) -> Gtk.Button:
    """With an icon alone, the tooltip is also what a screen reader says."""
    made = Gtk.Button(valign=Gtk.Align.CENTER)
    if text and icon:
        made.set_child(Adw.ButtonContent(label=text, icon_name=icon))
    elif icon:
        made.set_icon_name(icon)
    else:
        made.set_label(text)
    if tooltip:
        made.set_tooltip_text(tooltip)
        if not text:
            made.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    for name in classes:
        made.add_css_class(name)
    if action:
        made.connect("clicked", lambda _: action())
    return made


def spoken(widget: Gtk.Widget, words: str) -> None:
    """What a screen reader says. In a menu button, a button inside of it is what gets the focus."""
    for part in (widget, *([widget.get_first_child()] if isinstance(widget, Gtk.MenuButton) else [])):
        part.update_property([Gtk.AccessibleProperty.LABEL], [words])


def _plain(made: Any, title: str, subtitle: str) -> Any:
    """The order counts: a row that gets its text while it is made still reads it as markup, whatever use_markup says."""
    made.set_use_markup(False)
    made.set_title(clean(title))
    made.set_subtitle(clean(subtitle, 1200))
    return made


def fold(title: str, subtitle: str = "", **options: Any) -> Adw.ExpanderRow:
    """A row that opens to more rows. Text is never read as markup."""
    return _plain(Adw.ExpanderRow(**options), title, subtitle)


def row(title: str, subtitle: str = "", *suffixes: Gtk.Widget, lines: int = 0,
        activate: Gtk.Widget | None = None) -> Adw.ActionRow:
    """A plain row. Text is never read as markup."""
    made = _plain(Adw.ActionRow(subtitle_lines=lines), title, subtitle)
    for suffix in suffixes:
        made.add_suffix(suffix)
    if activate:
        made.set_activatable_widget(activate)
    return made


def group(title: str = "", description: str = "", *rows: Gtk.Widget) -> Adw.PreferencesGroup:
    made = Adw.PreferencesGroup(title=GLib.markup_escape_text(title), description=GLib.markup_escape_text(description))
    for child in rows:
        made.add(child)
    return made


def nothing_yet(title: str, text: str) -> Gtk.Widget:
    """For a list without entries: what would be here, and how it gets here."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=18, margin_bottom=18)
    for made in (label(title, "title-3", xalign=0.5), label(text, "dim-label", xalign=0.5)):
        made.set_justify(Gtk.Justification.CENTER)
        box.append(made)
    return box


def let_go(dialog: Adw.Dialog, jobs: Jobs, *names: str) -> None:
    """Forget these jobs when the dialog closes, and take it apart once it has left the window.

    What it remembers and the handlers of its widgets hold each other where Python cannot see it, so every dialog that was ever
    open would stay in memory. After this, nothing in it may be used any more.
    """
    def left(*_: Any) -> None:
        if not dialog.get_parent():
            GLib.idle_add(lambda: dialog.set_child(None) or vars(dialog).clear())

    dialog.connect("closed", lambda _: [jobs.forget(name) for name in names])
    dialog.connect("notify::parent", left)


# ---- asking and telling
def ask(parent: Gtk.Widget, heading: str, body: str, answers: Sequence[tuple[str, str, str]], done: Callable[[str], Any],
        careful: bool = False) -> Adw.AlertDialog:
    """answers: (id, words on the button, "" or "suggested" or "destructive"). Closing it is "cancel".

    careful: a hasty Enter is a no, too.
    """
    dialog = Adw.AlertDialog(heading=heading, body=body, body_use_markup=False, heading_use_markup=False, close_response="cancel")
    looks = {"suggested": Adw.ResponseAppearance.SUGGESTED, "destructive": Adw.ResponseAppearance.DESTRUCTIVE}
    dialog.add_response("cancel", "Cancel")
    for name, words, look in answers:
        dialog.add_response(name, words)
        if look:
            dialog.set_response_appearance(name, looks[look])
    safe = next((name for name, _, look in answers if look == "suggested"), "cancel")
    dialog.set_default_response("cancel" if careful else safe)
    dialog.connect("response", lambda _, response: done(response) if response != "cancel" else None)
    dialog.present(parent)
    return dialog


def tell(parent: Gtk.Widget, heading: str, body: str = "", extra: Gtk.Widget | None = None) -> Adw.AlertDialog:
    dialog = Adw.AlertDialog(heading=heading, body=body, body_use_markup=False, heading_use_markup=False)
    dialog.add_response("close", "Close")
    if extra:
        dialog.set_extra_child(extra)
    dialog.present(parent)
    return dialog


def tell_error(parent: Gtk.Widget, error: BaseException, heading: str = "That did not work") -> Adw.AlertDialog:
    """What we know how to explain is explained. For anything else there are details to copy into a report."""
    if isinstance(error, OnigiriError):
        return tell(parent, heading, "\n\n".join(filter(None, (sentence(error.message), clean(error.hint, 1200)))))
    if isinstance(error, OSError) and error.strerror:  # a full disk or a folder that belongs to somebody else
        return tell(parent, heading, sentence(f"{error.filename or 'A file'}: {error.strerror}"))
    details = "".join(traceback.format_exception(error))
    text = Gtk.TextView(buffer=Gtk.TextBuffer(text=details), editable=False, monospace=True, cursor_visible=False,
                        top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
    text.update_property([Gtk.AccessibleProperty.LABEL], ["Details of the error"])
    scroller = Gtk.ScrolledWindow(child=text, min_content_height=160, max_content_height=260, propagate_natural_height=True)
    scroller.add_css_class("card")
    dialog = tell(parent, "Something unexpected went wrong",
                  "This is a mistake in Onigiri. Your files were not left half changed. "
                  "Please report it together with these details.", scroller)
    dialog.add_response("copy", "Copy details")
    dialog.connect("response", lambda _, answer: parent.get_clipboard().set(details) if answer == "copy" else None)
    return dialog


# ---- differences
def diff_view(text: str) -> Gtk.Widget:
    """A diff in colour. Long ones are cut, because nobody reads them and laying them out takes time."""
    lines = text.rstrip("\n").split("\n")
    if len(lines) > MAX_DIFF_LINES:
        lines = [*lines[:MAX_DIFF_LINES], f"… and {len(lines) - MAX_DIFF_LINES} more lines"]
    buffer = Gtk.TextBuffer()
    names = {"+": "added", "-": "removed", "@": "place"}
    for name, color in (("added", "#2a9d62"), ("removed", "#d9475a"), ("place", "#7d86a5")):
        buffer.create_tag(name, foreground=color)
    for number, line in enumerate(lines):
        shown = clean(line, 2000) + ("\n" if number < len(lines) - 1 else "")
        tag = None if line.startswith(("+++", "---")) else names.get(line[:1])
        if tag:
            buffer.insert_with_tags_by_name(buffer.get_end_iter(), shown, tag)
        else:
            buffer.insert(buffer.get_end_iter(), shown)
    view = Gtk.TextView(buffer=buffer, editable=False, monospace=True, cursor_visible=False, top_margin=9, bottom_margin=9,
                        left_margin=12, right_margin=12)
    view.add_css_class("diff")
    view.update_property([Gtk.AccessibleProperty.LABEL], ["Changes in this file, line by line"])
    scroller = Gtk.ScrolledWindow(child=view, propagate_natural_height=True, max_content_height=320)
    scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    return scroller


# ---- files
def _filter(name: str, patterns: Sequence[str]) -> Gio.ListStore:
    wanted = Gtk.FileFilter(name=name)
    for pattern in patterns:
        wanted.add_suffix(pattern)
    everything = Gtk.FileFilter(name="All files")
    everything.add_pattern("*")
    filters = Gio.ListStore.new(Gtk.FileFilter)
    filters.append(wanted)
    filters.append(everything)
    return filters


PICTURES = ("Pictures", ("png", "jpg", "jpeg", "webp", "avif", "bmp", "gif"))
THEMES = ("Onigiri themes", ("onigiri", "toml"))
BACKUPS = ("Onigiri backups", ("gz",))


def choose_file(parent: Gtk.Widget, title: str, kind: tuple[str, Sequence[str]], done: Callable[[Path], Any],
                folder: Path | None = None) -> None:
    dialog = Gtk.FileDialog(title=title, filters=_filter(*kind), modal=True)
    if folder and folder.is_dir():
        dialog.set_initial_folder(Gio.File.new_for_path(str(folder)))
    dialog.open(parent.get_root(), None, lambda source, result: _chosen(source.open_finish, result, done))


def choose_target(parent: Gtk.Widget, title: str, name: str, done: Callable[[Path], Any]) -> None:
    """Where to save something. The file dialog asks before it lets anyone overwrite a file."""
    dialog = Gtk.FileDialog(title=title, initial_name=name, modal=True)
    dialog.save(parent.get_root(), None, lambda source, result: _chosen(source.save_finish, result, done))


def _chosen(finish: Callable[[Any], Gio.File], result: Any, done: Callable[[Path], Any]) -> None:
    try:
        file = finish(result)
    except GLib.Error:  # closed without choosing
        return
    path = file.get_path() if file else None
    if path:
        done(Path(path))
