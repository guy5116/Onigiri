"""The application. cli.py calls run(); everything else follows from the window."""

from __future__ import annotations

import sys
import traceback
from importlib import resources
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from onigiri.ctx import Ctx  # noqa: E402
from onigiri.errors import OnigiriError  # noqa: E402
from onigiri.gui.pages import find  # noqa: E402

APP_ID = "io.github.guy5116.onigiri"
NEEDED = (1, 7)  # libadwaita: ToggleGroup, WrapBox, dismiss_all


class App(Adw.Application):
    def __init__(self, ctx: Ctx, page: str | None = None):
        # In the sandbox every start is a program of its own, and never talks to a real window that is open.
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.NON_UNIQUE if ctx.sandbox else Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.ctx = ctx
        self.page = page
        self.problem: Exception | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(resources.files("onigiri.gui").joinpath("style.css").read_text("utf-8"))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.Window.set_default_icon_name(APP_ID)

    def do_activate(self) -> None:
        window = self.get_active_window()
        if not window:
            from onigiri.gui.window import Window

            sys.excepthook = self._unexpected
            try:
                window = Window(self, self.ctx, self.page)
            except Exception as error:  # without a window nobody could end the program; the command line says what is wrong
                self.problem = error
                self.quit()
                return
        window.present()

    def _unexpected(self, kind: type[BaseException], error: BaseException, trace: Any) -> None:
        """A mistake in a click or key handler ends up here. It is told in a dialog, and the window goes on working."""
        traceback.print_exception(kind, error, trace)
        window = self.get_active_window()
        if window and issubclass(kind, Exception):
            window.show_error(error.with_traceback(trace))


def run(ctx: Ctx, page: str | None = None) -> int:
    """Open the window and stay until it is closed. page is the id of the page to begin with."""
    if page:
        page = find(page).id  # complain about typos before anything opens
    if not Gdk.Display.get_default():  # Gtk.init_check() only tells the truth the first time, and that was the import
        raise OnigiriError("there is no screen to open a window on", "Everything works in the terminal too: onigiri --help")
    if (Adw.MAJOR_VERSION, Adw.MINOR_VERSION) < NEEDED:
        raise OnigiriError(f"the window needs libadwaita {'.'.join(map(str, NEEDED))} or newer, and this is "
                           f"{Adw.MAJOR_VERSION}.{Adw.MINOR_VERSION}", "Everything works in the terminal too: onigiri --help")
    app = App(ctx, page)
    code = app.run(sys.argv[:1])
    if app.problem:
        raise app.problem
    return code
