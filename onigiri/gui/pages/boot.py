"""The boot menu and the splash: how they look, a try-out without risk, and then step by step onto this computer.

Nothing on this page starts by itself. What touches the boot partition is done by the helper, which asks for a password,
checks everything again and puts everything back if something fails. This page says what happens, and what came out of it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gdk, GLib, Gtk

from onigiri import schema
from onigiri.boot.client import INSTALL, Boot
from onigiri.errors import BootError
from onigiri.gui import dialogs
from onigiri.gui.pages.base import Page
from onigiri.gui.preview import texture
from onigiri.theme import Theme

GUIDE = "https://github.com/guy5116/Onigiri/blob/main/docs/RECOVERY.md"
HERE = Path(__file__).resolve().parents[3]
NAMES = {"menu": "Boot menu", "splash": "Splash"}
MENU_SIZE, SPLASH_SIZE = (1280, 720), (512, 288)
CALM = 450  # milliseconds without an edit before the pictures are drawn again


def look_of(theme: Theme) -> tuple[Any, ...]:
    """Everything the boot look depends on. As long as this is the same, so are the pictures and an earlier check."""
    keys = [key for key in schema.fields() if key.startswith(("boot.", "colors.", "terminal.", "wallpaper.path"))]
    return *map(theme.get, keys), *(_version(theme.path(key)) for key in ("wallpaper.path", "boot.wallpaper"))


def _version(path: Path | None) -> int:
    """Another picture may lie under the same name by now."""
    try:
        return path.stat().st_mtime_ns if path else 0
    except OSError:
        return 0


class Film(Gtk.Picture):
    """The splash, moving. It stands still for people who switched animations off, and while nobody can see it."""

    __gtype_name__ = "OnigiriFilm"

    def __init__(self) -> None:
        super().__init__(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        self.frames: list[Gdk.Texture] = []
        self.fps = 25.0
        self.playing = True
        self._begun = self._ticks = 0
        for signal in ("map", "unmap"):
            self.connect(signal, lambda _: self._run())

    def play(self, frames: list[Gdk.Texture], fps: float) -> None:
        self.frames, self.fps, self._begun = frames, max(1.0, fps), 0
        self.set_paintable(frames[len(frames) // 2] if frames else None)
        self._run()

    def pause(self, on: bool) -> None:
        self.playing = not on
        self._run()

    def _run(self) -> None:
        """Only while it moves and can be seen: each tick keeps the whole window drawing."""
        wanted = self.playing and self.get_mapped() and bool(self.frames)
        if wanted and not self._ticks:
            self._ticks = self.add_tick_callback(self._tick)
        elif self._ticks and not wanted:
            self.remove_tick_callback(self._ticks)
            self._ticks = 0

    def _tick(self, _: Gtk.Widget, clock: Gdk.FrameClock) -> bool:
        now = clock.get_frame_time()
        self._begun = self._begun or now
        frame = self.frames[int((now - self._begun) / 1e6 * self.fps) % len(self.frames)]
        if self.get_paintable() is not frame:
            self.set_paintable(frame)
        return True


class Screen(Gtk.Widget):
    """A frame that is always as high as a screen of its width. A picture alone would shrink to nothing in a scrolled page."""

    __gtype_name__ = "OnigiriScreen"

    def __init__(self, child: Gtk.Widget):
        super().__init__(overflow=Gtk.Overflow.HIDDEN)
        self.add_css_class("screen")
        self.add_css_class("monitor")
        self._child = child
        child.set_parent(self)

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        self._child.measure(orientation, for_size)
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 160, 620, -1, -1
        height = round((for_size if for_size > 0 else 620) * 9 / 16)
        return height, height, -1, -1

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        self._child.measure(Gtk.Orientation.HORIZONTAL, -1)
        self._child.allocate(width, height, -1, None)

    def do_dispose(self) -> None:
        if self._child:
            self._child.unparent()
            self._child = None
        Gtk.Widget.do_dispose(self)


class PAGE(Page):
    title = "Boot"
    intro = ("The menu and the animation you see while the computer starts. Applying a theme never touches them: they have their "
             "own steps below.")

    def groups(self) -> Iterable[Gtk.Widget]:
        self._drawn: Any = None
        self._photo = False  # the picture of the menu is one of the real menu
        self._checked: Any = None  # (look, parts) of the last check that went well
        self._later = 0
        self._visible = False
        self._unclear = False  # nobody knows how the last step ended; looking can tell
        self._needed = "?"  # what is missing before the helper can be used; not known yet
        self.unsupported: dict[str, str | None] = {"menu": None, "splash": None}
        self._danger = Adw.Bin(visible=False)
        yield self._danger
        yield self._pictures()
        fields = schema.by_section().get("boot", [])
        yield self.settings([f for f in fields if not f.name.startswith("splash")], "Boot menu")
        yield self.settings([f for f in fields if f.name.startswith("splash")], "Splash")
        yield from self._steps()

    # ---- pictures
    def _pictures(self) -> Gtk.Widget:
        self._menu = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        self._menu.set_alternative_text("How the boot menu will look")
        self.film = Film()
        self.film.set_alternative_text("How the splash will look")
        self._screens = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self._screens.add_named(self._menu, "menu")
        self._screens.add_named(self.film, "splash")
        self._drawing = Adw.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        over = Gtk.Overlay(child=self._screens)
        over.add_overlay(self._drawing)
        frame = Screen(over)
        self._which = Adw.ToggleGroup()
        for name, words in NAMES.items():
            self._which.add(Adw.Toggle(name=name, label=words))
        self._which.connect("notify::active-name", lambda *_: self._turn())
        self._play = dialogs.button("", "media-playback-pause-symbolic", "Pause", self._play_or_pause, "flat", "circular")
        self._try = dialogs.button("Try it for real", "",
                                   "Starts the real boot menu in a virtual machine. Your computer is not touched.",
                                   self.try_out)
        self._caption = dialogs.label("", "dim-label", "caption")
        bar = Adw.WrapBox(child_spacing=8, line_spacing=8)
        for widget in (self._which, self._play, self._try):
            bar.append(widget)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for widget in (frame, bar, self._caption):
            box.append(widget)
        if not self.window.get_settings().get_property("gtk-enable-animations"):
            self._play_or_pause()
        self._turn()
        return box

    def _turn(self) -> None:
        name = self._which.get_active_name() or "menu"
        self._screens.set_visible_child_name(name)
        self._play.set_visible(name == "splash")
        self._try.set_visible(name == "menu")
        self._caption.set_label("A drawing of the animation, at its real speed." if name == "splash" else
                                "A photo of the real boot menu, taken in a virtual machine." if self._photo else
                                "A drawing from your theme.")

    def _play_or_pause(self) -> None:
        on = not self.film.playing
        self.film.pause(not on)
        self._play.set_icon_name(f"media-playback-{'pause' if on else 'start'}-symbolic")
        self._play.set_tooltip_text("Pause" if on else "Play")
        self._play.update_property([Gtk.AccessibleProperty.LABEL], ["Pause" if on else "Play"])

    def refresh(self) -> None:
        super().refresh()
        if self._visible:
            self._draw_soon()
        self._show_steps()

    def shown(self) -> None:
        self._visible = True
        self._look_around()
        self._draw_soon(1)

    def hidden(self) -> None:
        self._visible = False
        if self._later:
            GLib.source_remove(self._later)
            self._later = 0

    def _draw_soon(self, wait: int = CALM) -> None:
        if look_of(self.editor.theme) == self._drawn:
            return
        if self._later:
            GLib.source_remove(self._later)
        self._later = GLib.timeout_add(wait, self._draw)

    def _draw(self) -> bool:
        self._later = 0
        self._drawn = look_of(self.editor.theme)
        self._drawing.set_visible(True)
        boot = Boot(self.window.ctx)
        theme, second = self.editor.snapshot(), self.editor.snapshot()

        def film() -> tuple[list[Gdk.Texture], float]:
            paths, fps = boot.preview_splash(second, SPLASH_SIZE)
            return [frame for path in paths if (frame := texture(path))], fps

        def menu_drawn(picture: Gdk.Texture | None) -> None:
            self._drawing.set_visible(False)
            self._show_menu(picture, photo=False)

        self.window.jobs.look("boot menu", lambda: texture(boot.preview_menu(theme, MENU_SIZE)), menu_drawn, self._not_drawn)
        self.window.jobs.look("boot splash", film, lambda found: self.film.play(*found), self._not_drawn)
        return False

    def _show_menu(self, picture: Gdk.Texture | None, *, photo: bool) -> None:
        self._menu.set_paintable(picture)
        self._photo = photo
        self._turn()  # says what it is, also after a problem

    def _not_drawn(self, error: BaseException) -> None:
        self._drawing.set_visible(False)
        self._caption.set_label(f"This look cannot be drawn. {dialogs.sentence(getattr(error, 'message', str(error)))}")

    def try_out(self) -> None:
        boot, theme, look = Boot(self.window.ctx, self._tell), self.editor.snapshot(), look_of(self.editor.theme)
        self._try.set_sensitive(False)
        self._drawing.set_visible(True)

        def finish() -> None:
            self._try.set_sensitive(True)
            self._drawing.set_visible(False)

        def done(picture: Gdk.Texture | None) -> None:
            finish()
            if look_of(self.editor.theme) == look:
                self._show_menu(picture, photo=True)
            else:
                self.window.toast("The look has changed since you tried it. Try it again to see the new one.")

        def failed(error: BaseException) -> None:
            finish()
            self.window.show_error(error, "The virtual machine could not show it")

        self.window.jobs.look("boot try", lambda: texture(boot.vm_preview(boot.build(theme, ["menu"]))), done, failed)

    # ---- onto this computer
    def _steps(self) -> Iterable[Gtk.Widget]:
        self._parts: dict[str, tuple[Adw.ActionRow, Gtk.Switch]] = {}
        for name, words in NAMES.items():
            switch = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
            switch.connect("notify::active", lambda *_: self._show_steps())
            self._parts[name] = dialogs.row(words, "", switch, activate=switch), switch
        yield dialogs.group("Put it on this computer",
                            "Only the look changes. What your computer starts, and how, stays exactly as it is.",
                            *(row for row, _ in self._parts.values()))

        self._command = dialogs.button("", "edit-copy-symbolic", "Copy the command", self._copy, "flat", "circular")
        self._helper = dialogs.row("", "", self._command)
        self._helper.set_title_lines(0)
        self._helper.set_title_selectable(True)
        self._helper_group = dialogs.group("A small helper is needed first",
                                           "It runs as root, does nothing but these steps, and asks for your password each time.",
                                           self._helper)
        self._helper_group.set_visible(False)
        yield self._helper_group

        self._check = dialogs.button("Check", "", "", self.check)
        self._install = dialogs.button("Install…", "", "", self.install)
        self._undo = dialogs.button("Undo…", "", "", self.undo)
        self._closer = dialogs.button("Look", "", "", self.status)
        self._install_row = dialogs.row("2. Install", "", self._install)
        guide = dialogs.button("Open", "", GUIDE, self.guide)
        yield dialogs.group(
            "", "", dialogs.row("Before you begin: the rescue guide",
                                "What to do if the computer ever does not start. Open it on your "
                                "phone as well, because then you cannot read it here.", guide),
            dialogs.row("1. Check", "Runs every test of a real installation on a copy. Nothing is changed.", self._check),
            self._install_row,
            dialogs.row("Undo", "Brings back the look from before Onigiri.", self._undo),
            dialogs.row("What is installed now", "Looks at the boot partition, your kernels and the boot backups.", self._closer))

        self._doing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
        yield self._doing
        self._result = Adw.Bin(visible=False)
        yield self._result

    def _look_around(self) -> None:
        """What is possible here. This only looks at files that anyone may read, so it asks for nothing."""
        boot = Boot(self.window.ctx)
        self.window.jobs.look("boot support", lambda: (boot.supported(), boot.helper_problem()), self._looked)

    def _looked(self, found: tuple[dict[str, str | None], str | None]) -> None:
        self.unsupported, problem = found
        for name, (row, switch) in self._parts.items():
            why = self.unsupported.get(name)
            row.set_subtitle(dialogs.sentence(why) if why else "")
            row.set_sensitive(not why)
            if why:
                switch.set_active(False)
        self._needed = problem or ""
        self._helper.set_title(dialogs.clean(self._needed))
        self._helper_group.set_visible(bool(problem) and bool(self.usable))
        self._show_steps()

    def _copy(self) -> None:
        self.window.get_clipboard().set(INSTALL)
        self.window.toast("Copied. Paste it into a terminal.")

    @property
    def usable(self) -> list[str]:
        return [name for name in NAMES if not self.unsupported.get(name)]

    @property
    def parts(self) -> list[str]:
        return [name for name in self.usable if self._parts[name][1].get_active()]

    def _wanted(self) -> tuple[Any, ...]:
        return look_of(self.editor.theme), tuple(self.parts)

    def busy(self, busy: bool) -> None:
        self._show_steps()

    def disk_changed(self) -> None:
        """The helper may have been installed in a terminal meanwhile."""
        self._look_around()

    def _show_steps(self) -> None:
        """Install is only offered for exactly the look that has just passed the check."""
        free = not self.window.jobs.changing and (self.window.ctx.sandbox or not self._needed)
        ready = self._checked == self._wanted()
        self._check.set_sensitive(free and bool(self.parts))
        self._install.set_sensitive(free and ready and bool(self.parts))
        for button in (self._undo, self._closer):
            button.set_sensitive(free and bool(self.usable))
        self._install_row.set_subtitle("The check went well. A backup is made first, and if a step fails, everything is put back."
                                       if ready else "Run the check first. It has to pass for the look you see above.")
        for button, on in ((self._check, not ready), (self._install, ready)):
            (button.add_css_class if on else button.remove_css_class)("suggested-action")

    # ---- the steps
    def _run(self, what: str, work: Callable[..., dict[str, Any]], done: Callable[[dict[str, Any]], None],
             prepare: Callable[[Boot], Any] | None = None, changes: bool = False) -> None:
        """One step in the background, with what the helper says shown as it comes in.

        prepare: drawing the pictures, which happens before the helper is asked. If that fails, nothing can be broken yet.
        """
        boot, asked = Boot(self.window.ctx, self._tell), []

        def job() -> dict[str, Any]:
            request = [prepare(boot)] if prepare else []
            asked.append(what)
            return work(boot, *request)

        def finished(answer: dict[str, Any]) -> None:
            self._doing.set_visible(False)
            done(answer)

        def failed(error: BaseException) -> None:
            self._doing.set_visible(False)
            self.trouble(error, changes and bool(asked))

        if not self.window.change(what, job, finished, failed):
            return
        while child := self._doing.get_first_child():
            self._doing.remove(child)
        line = Gtk.Box(spacing=10)
        line.append(Adw.Spinner())
        line.append(dialogs.label(what, "heading"))
        self._doing.append(line)
        self._doing.append(dialogs.label("Do not switch the computer off until this is done." if changes else
                                         "This changes nothing about how the computer starts.", "dim-label"))
        self._doing.set_visible(True)
        self._result.set_visible(False)

    def _tell(self, text: str) -> None:
        """Called from the thread that does the work."""
        GLib.idle_add(self._told, text)

    def _told(self, text: str) -> bool:
        lines = []
        child = self._doing.get_first_child()
        while child:
            lines.append(child)
            child = child.get_next_sibling()
        for old in lines[2:-6]:
            self._doing.remove(old)
        self._doing.append(dialogs.label(dialogs.clean(text), "caption"))
        return False

    def _show_result(self, title: str, message: str, warnings: Iterable[str] = (), *more: Gtk.Widget) -> None:
        rows: list[Gtk.Widget] = []
        good = dialogs.row(title, dialogs.sentence(message) if message else "")
        icon = Gtk.Image(icon_name="object-select-symbolic")
        icon.add_css_class("success")
        good.add_prefix(icon)
        rows.append(good)
        for warning in warnings:
            made = dialogs.row(dialogs.sentence(warning))
            made.set_title_lines(0)
            sign = Gtk.Image(icon_name="dialog-warning-symbolic", tooltip_text="Worth knowing")
            sign.add_css_class("warning")
            made.add_prefix(sign)
            rows.append(made)
        self._result.set_child(dialogs.group("Result", "", *rows, *more))
        self._result.set_visible(True)
        GLib.timeout_add(80, self._scroll_to_result)  # once it has its place

    def _scroll_to_result(self) -> bool:
        found, box = self._result.compute_bounds(self.scroller)
        if found and self._result.get_mapped():
            adjustment = self.scroller.get_vadjustment()
            below = box.get_y() + box.get_height() - self.scroller.get_height() + 24
            adjustment.set_value(adjustment.get_value() + max(0, below))
        return False

    def check(self) -> None:
        wanted, theme, parts = self._wanted(), self.editor.snapshot(), self.parts

        def done(answer: dict[str, Any]) -> None:
            self._checked = wanted
            self._show_steps()
            self._show_result("All checks passed", answer.get("message") or "Nothing was changed.", answer.get("warnings", ()))

        self._run("Checking", lambda boot, request: boot.check(request), done, lambda boot: boot.build(theme, parts))

    def install(self) -> None:
        wanted, theme, parts = self._wanted(), self.editor.snapshot(), self.parts
        if wanted != self._checked or not parts:
            return

        def done(answer: dict[str, Any]) -> None:
            self._all_is_well()
            after = dialogs.row("Next", "Restart when it suits you. If you have several kernels, the others keep the old splash "
                                "until the new one has worked once.")
            self._show_result("Installed", answer.get("message", ""), answer.get("warnings", ()),
                              *([after] if "splash" in parts else []))

        def answered(_: str) -> None:
            self._run("Installing", lambda boot, request: boot.install(request), done, lambda boot: boot.build(theme, parts),
                      changes=True)

        names = " and ".join(NAMES[part].lower() for part in parts)
        what = ["Your boot files are backed up.", f"The look of the {names} is changed. Your boot entries stay untouched."]
        if "splash" in parts:
            what.append("The boot image of the running kernel is built again, which takes a minute or two.")
        what += ["Everything is read back and checked. If something is wrong, it is put back at once.",
                 "Keep the computer switched on, and on mains power if it is a laptop. You will be asked for your password."]
        dialogs.ask(self.window, "Change how this computer boots?", "\n\n".join(what),
                    [("install", "Install", "suggested")], answered, careful=True)

    def other_kernels(self) -> None:
        """The second step: after it, no kernel has the old splash any more."""

        def done(answer: dict[str, Any]) -> None:
            self._all_is_well()
            self._show_result("Installed for all kernels", answer.get("message", ""), answer.get("warnings", ()))

        dialogs.ask(self.window, "Give all kernels the new splash?",
                    "The running kernel has started with it, so it works on this "
                    "computer. After this step no boot entry has the old splash any more. Your boot entries stay untouched.",
                    [("install", "Install for all", "suggested")],
                    lambda _: self._run("Installing for the other kernels", lambda boot: boot.install(all_kernels=True), done,
                                        changes=True),
                    careful=True)

    def undo(self) -> None:
        parts = self.usable

        def done(answer: dict[str, Any]) -> None:
            self._all_is_well()
            self._show_result("The old look is back", answer.get("message", ""), answer.get("warnings", ()))

        dialogs.ask(self.window, "Bring back the boot look from before Onigiri?",
                    "The menu and the splash become what they were. "
                    "Your boot entries stay untouched. You will be asked for your password.",
                    [("undo", "Bring it back", "suggested")],
                    lambda _: self._run("Bringing back the old look", lambda boot: boot.undo(parts), done, changes=True),
                    careful=True)

    def restore(self, name: str, words: str) -> None:
        def done(answer: dict[str, Any]) -> None:
            self._all_is_well()
            self._show_result("Restored", answer.get("message", ""), answer.get("warnings", ()))

        dialogs.ask(self.window, "Restore this boot backup?",
                    f"The look of the menu and the splash becomes that of: {words}. Your boot "
                    "entries stay untouched. You will be asked for your password.", [("restore", "Restore", "suggested")],
                    lambda _: self._run("Restoring the boot look", lambda boot: boot.restore(name), done, changes=True),
                    careful=True)

    def back_up(self) -> None:
        self._run("Backing up the boot files", lambda boot: boot.backup("made in the window"),
                  lambda answer: self._show_result("Backed up", answer.get("message", ""), answer.get("warnings", ())))

    # ---- what is installed
    def status(self) -> None:
        self._run("Looking at the boot files", lambda boot: boot.status(), self.show_status)

    def show_status(self, answer: dict[str, Any]) -> None:
        """The helper's answer is data from another program: anything may be missing."""
        splash, menu = (answer.get(part) if isinstance(answer.get(part), dict) else {} for part in ("splash", "menu"))
        rows, warnings = [], []
        looks = {"onigiri": "From Onigiri", "other": "A look of your own", "plain": "Without a look"}
        rows.append(dialogs.row("Boot menu", menu.get("problem") or looks.get(menu.get("look", ""), "Not known")))
        rows.append(dialogs.row("Splash", splash.get("problem") or splash.get("theme") or "None"))
        kernels = [kernel for kernel in splash.get("kernels") or [] if isinstance(kernel, dict)]
        for kernel in kernels:
            state = {True: "has the Onigiri splash", False: "has the splash from before"}.get(kernel.get("onigiri"),
                                                                                                   "its boot image cannot be read")
            running = ", running now" if kernel.get("running") else ""
            if kernel.get("healthy") is False:
                warnings.append(f"the boot image of {kernel.get('name', 'a kernel')} is damaged")
            rows.append(dialogs.row(f"Kernel {kernel.get('name', '')}",
                                    f"{kernel.get('version') or 'Unknown version'}, {state}{running}"))
        if splash.get("all_kernels"):
            rows.append(dialogs.row("The new splash works", "Give it to your other kernels too",
                                    dialogs.button("Install for all…", "", "", self.other_kernels, "suggested-action")))
        backups = [b for b in answer.get("backups") or [] if isinstance(b, dict) and b.get("id")]
        fold = dialogs.fold(f"{len(backups)} boot {'backup' if len(backups) == 1 else 'backups'}")
        fold.add_suffix(dialogs.button("Back up now", "", "", self.back_up))
        for backup in backups:
            name, words = str(backup["id"]), str(backup.get("note") or backup["id"])
            fold.add_row(dialogs.row(words, name, dialogs.button("Restore…", "", "", lambda n=name, w=words: self.restore(n, w))))
        rows.append(fold)
        if answer.get("interrupted"):
            warnings.append("the last change of the boot look was cut off. Press Undo to put things in order")
        warnings += [str(problem) for problem in answer.get("damaged") or []]
        # An empty list of damaged files also comes from a helper that could not find the boot partition at all.
        looked = "problem" in menu and not menu["problem"] and answer.get("damaged") == [] and bool(kernels)
        sound = looked and all(kernel.get("healthy") is True for kernel in kernels)
        if self._unclear and sound and answer.get("interrupted") is False and not answer.get("busy"):
            self._all_is_well()
            self.window.toast("Looked again: all boot files are in order.")
        elif self._unclear:
            warnings.append("this does not show that all is well, so do not restart yet. Press Undo or open the rescue guide")
        self._show_result("Looked at the boot files", answer.get("message", ""), warnings, *rows)
        if answer.get("damaged") and answer.get("starts") is not True:  # else it is only an old entry of something else
            self._unclear = True
            self.alarm("A boot file is damaged", f"{'. '.join(map(str, answer['damaged']))}. The computer may not start.")

    # ---- trouble
    def trouble(self, error: BaseException, changing: bool) -> None:
        """If the computer may not start any more, nothing else on the page is as important.

        changing: the helper had been asked to change something, so an error that nobody foresaw is a reason to worry.
        """
        self._checked = None
        self._show_steps()
        if isinstance(error, BootError) and error.safe_to_restart is False:
            self.alarm("Do not restart your computer yet", error.message.partition(": ")[2] or error.message, error.hint)
        elif changing and (not isinstance(error, BootError) or error.safe_to_restart is None):
            self._unclear = True
            self.alarm("Do not restart yet: it is not clear how this ended",
                       getattr(error, "message", "").partition(": ")[2] or str(error) or type(error).__name__,
                       "Press Look next to “What is installed now” to find out. " + getattr(error, "hint", ""))
        else:
            self.window.show_error(error, "Nothing was changed")

    def alarm(self, heading: str, text: str, hint: str = "") -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("stop")
        box.append(dialogs.label(heading, "title-3"))
        for part in filter(None, (text, hint)):
            box.append(dialogs.label(dialogs.sentence(part), select=True))
        line = Adw.WrapBox(child_spacing=8, line_spacing=8, margin_top=4)
        line.append(dialogs.button("Open the rescue guide", "", GUIDE, self.guide))
        line.append(dialogs.button("Undo the boot look…", "", "", self.undo))
        box.append(line)
        self._danger.set_child(box)
        self._danger.set_visible(True)
        self.window.set_danger(heading)
        self.scroller.get_vadjustment().set_value(0)
        dialogs.tell(self.window, heading, "\n\n".join(dialogs.sentence(part) for part in (text, hint) if part))

    def _all_is_well(self) -> None:
        self._checked, self._unclear = None, False
        self._danger.set_visible(False)
        self.window.set_danger("")
        self._show_steps()

    def guide(self) -> None:
        """The copy next to the program if there is one, because without a working system there is no web either."""
        local = HERE / "docs/RECOVERY.md"
        self.window.open_guide(local if local.is_file() else None, GUIDE)

    # ---- for dev/gui-shot
    def shoot_confirm(self) -> None:
        self._checked = self._wanted()
        self.install()

    def shoot_danger(self) -> None:
        error = BootError("DO NOT RESTART YET: the boot image could not be put back",
                          "Free some space on /boot, then press Undo.")
        error.safe_to_restart = False
        self.trouble(error, True)
        self.window.get_visible_dialog().force_close()

    def shoot_status(self) -> None:
        self.show_status({"menu": {"look": "onigiri"}, "splash": {"theme": "onigiri", "all_kernels": True, "kernels": [
            {"name": "linux-cachyos", "version": "7.4.0-3", "running": True, "onigiri": True, "healthy": True},
            {"name": "linux-lts", "version": "6.18.2-1", "running": False, "onigiri": False, "healthy": True}]},
            "backups": [{"id": "20261226-1", "note": "before the splash"}]})
