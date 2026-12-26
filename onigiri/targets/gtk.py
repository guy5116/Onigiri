"""The look of ordinary apps: GTK 3 and 4 (libadwaita), mouse cursor, icons, fonts, and Qt.

GTK reads ~/.config/gtk-3.0/gtk.css and gtk-4.0/gtk.css when an app starts. We put our colours next to them (onigiri.css)
and add one @import at the end, because in GTK an import may stand anywhere and the last definition of a colour wins.
What the desktop offers as a setting (dark or light, cursor, icons, fonts) goes through gsettings, which running apps
follow at once. settings.ini is only touched where somebody already uses it: X11 apps still read it.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from onigiri import color as c
from onigiri import fsio
from onigiri.ctx import Ctx, Runner
from onigiri.errors import OnigiriError
from onigiri.stage import Stage
from onigiri.targets import noctalia
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.targets.terminals import note_below, stay_below
from onigiri.theme import Theme

INTERFACE = "org.gnome.desktop.interface"
VERSIONS = ("3.0", "4.0")
GENERIC_FONTS = {"sans", "sans-serif", "serif", "monospace", "system-ui", "cursive", "fantasy"}


# ---- what is installed; also used by the GUI and other targets
def _data_dirs() -> list[Path]:
    return [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d.startswith("/")]


def _subfolders(*folders: Path) -> list[Path]:
    found = []
    for folder in folders:
        try:
            found += [p for p in folder.iterdir() if p.is_dir()]
        except OSError:
            continue
    return found


def icon_folders(ctx: Ctx) -> list[Path]:
    return _subfolders(ctx.data / "icons", ctx.home / ".icons", *(d / "icons" for d in _data_dirs()))


def installed_cursor_themes(ctx: Ctx) -> list[str]:
    return sorted({p.name for p in icon_folders(ctx) if p.name != "default" and (p / "cursors").is_dir()}, key=str.lower)


def installed_icon_themes(ctx: Ctx) -> list[str]:
    """Without cursor-only themes, and without hicolor and the like, which only fill gaps in other themes."""
    names = set()
    for folder in icon_folders(ctx):
        try:
            text = (fsio.read_bytes(folder / "index.theme") or b"").decode("utf-8", "replace")
        except (OnigiriError, OSError):
            continue
        hidden = re.search(r"^Hidden\s*=\s*true", text, re.M | re.I) and folder.name != "Adwaita"
        if re.search(r"^Directories\s*=\s*\S", text, re.M) and not hidden and folder.name != "default":
            names.add(folder.name)
    return sorted(names, key=str.lower)


def installed_gtk_themes(ctx: Ctx) -> list[str]:
    folders = _subfolders(ctx.data / "themes", ctx.home / ".themes", *(d / "themes" for d in _data_dirs()))
    return sorted({p.name for p in folders if (p / "gtk-3.0").is_dir()}, key=str.lower)


@lru_cache(maxsize=4)
def _font_families(runner: Runner, pattern: str) -> tuple[tuple[str, ...], ...]:
    """Every font with all the names it goes by. The Runner is part of the key so that each run asks once."""
    result = runner.run(["fc-list", "--format", "%{[]family{%{family}\\t}}\\n", pattern], effect=False, timeout=20)
    return tuple({tuple(filter(None, line.split("\t"))) for line in result.out.splitlines() if line.strip()})


def installed_fonts(ctx: Ctx, monospace: bool = False) -> list[str]:
    """Font families, each under its main name. monospace also lists the double-width ones that terminals use."""
    patterns = (":spacing=mono", ":spacing=dual") if monospace else (":",)
    return sorted({names[0] for pattern in patterns for names in _font_families(ctx.runner, pattern)}, key=str.lower)


def font_installed(ctx: Ctx, family: str) -> bool:
    """Under any of its names. True if nobody can tell."""
    known = {name.lower() for names in _font_families(ctx.runner, ":") for name in names}
    return not known or family.lower() in known | GENERIC_FONTS


# ---- gsettings values are GVariant text
def gvariant(text: str) -> str:
    """'text' the way gsettings prints it, so that before and after can be compared."""
    quote = '"' if "'" in text else "'"
    return quote + text.replace("\\", "\\\\").replace(quote, "\\" + quote) + quote


def plain(value: str | None) -> str | None:
    """The other way round. None for anything that is not text."""
    try:
        text = ast.literal_eval(value or "")  # GVariant quotes and escapes like Python does
    except (ValueError, SyntaxError):
        return None
    return text if isinstance(text, str) else None


def _gsetting(stage: Stage, key: str, value: str) -> None:
    """An older GNOME may not know the key (accent-color is from 2024). Setting it would fail, and undo everything."""
    name = f"{INTERFACE} {key}"
    if stage.ctx.sandbox or stage.get_setting("gsettings", name) is not None:
        stage.set_setting("gsettings", name, value)


# ---- files that several of these targets share
def _ini_files(ctx: Ctx) -> list[Path]:
    return [ctx.config / f"gtk-{version}" / "settings.ini" for version in VERSIONS]


def _set_ini(stage: Stage, name: str, values: dict[str, str], files: Sequence[Path] | None = None) -> None:
    """GTK merges sections of the same name, and the last value wins. Without values, our lines go away."""
    for path in _ini_files(stage.ctx) if files is None else files:
        if values and (stage.read(path) or "").strip() and not _locked(path):
            stage.set_block(path, name, "\n".join(["[Settings]", *(f"{k}={v}" for k, v in values.items())]), comment="#")
        else:
            stage.remove_block(path, name)


def _locked(path: Path) -> str | None:
    """Why this file cannot be extended: a link into a theme that belongs to the system (or to Nix), or to nowhere."""
    if not path.exists():
        return "is a link to a file that does not exist" if path.is_symlink() else None
    return None if os.access(path, os.W_OK) else f"is write-protected ({os.path.realpath(path)})"


def _missing(target: str, kind: str, name: str, installed: Sequence[str]) -> Problem:
    import difflib

    close = difflib.get_close_matches(name, installed, 1, 0.5)
    hint = f"Install it, or choose another{f', for example {close[0]}' if close else ''}."
    return Problem(target, f"the {kind} {name!r} is not installed, so your {kind} stays as it is", hint, fatal=False)


class Gtk(Target):
    id = "gtk"
    name = "GTK apps"
    section = "colors"
    summary = "Colours of file managers, settings and most other windows; also tells apps and websites to be dark or light."
    restart = "GTK apps that are already open show the new colours when you reopen them."
    # What GNOME calls its accent colours. Sandboxed apps (Flatpak) and some websites only know these nine.
    ACCENTS = {"blue": "#3584e4", "teal": "#2190a4", "green": "#3a944a", "yellow": "#c88800", "orange": "#ed5b00",
               "red": "#e62d42", "pink": "#d56199", "purple": "#9141ac"}

    def _css(self, ctx: Ctx, version: str) -> Path:
        return ctx.config / f"gtk-{version}" / "gtk.css"

    def _own(self, ctx: Ctx, version: str) -> Path:
        return ctx.config / f"gtk-{version}" / "onigiri.css"

    def detect(self, ctx: Ctx) -> str | None:
        used = ctx.has("gsettings", "gtk-launch", "gtk4-launch") or any((ctx.config / f"gtk-{v}").is_dir() for v in VERSIONS)
        return None if used else "GTK is not installed"

    def render(self, theme: Theme, stage: Stage) -> None:
        for version in VERSIONS:
            css = self._css(stage.ctx, version)
            reason = _locked(css)
            if reason:
                stage.notes.append(f"{stage.ctx.tilde(css)} {reason}, so GTK {version[0]} apps keep their colours. "
                                   "Delete it and apply again to change that.")
                continue
            stage.write(self._own(stage.ctx, version), stylesheet(theme, version))
            stay_below(stage, css, "colours", r'^@import url\("noctalia\.css"\);')
            stage.set_block(css, "colours", '@import url("onigiri.css");', comment="/*")
            note_below(stage, css, "colours", r"^[ \t]*(@import\b[^;\n]*|@define-color\b[^;\n]*)")
        self._settings(theme, stage)

    def _settings(self, theme: Theme, stage: Stage) -> None:
        _gsetting(stage, "color-scheme", gvariant(f"prefer-{theme.mode}"))
        _gsetting(stage, "accent-color", gvariant(self.nearest_accent(theme["colors.accent"])))
        ini = {"gtk-application-prefer-dark-theme": "true" if theme.dark else "false"}
        now = plain(stage.get_setting("gsettings", f"{INTERFACE} gtk-theme")) or ""
        wanted = "adw-gtk3-dark" if theme.dark else "adw-gtk3"
        if now and not re.match(r"(adw-gtk3|Adwaita)(-dark)?\Z|Default\Z", now):
            stage.notes.append(f"GTK 3 apps use the theme {now}, which has its own colours. "
                               f"To give them these: gsettings set {INTERFACE} gtk-theme {wanted}")
        elif wanted in installed_gtk_themes(stage.ctx):
            _gsetting(stage, "gtk-theme", gvariant(wanted))
            ini = {"gtk-theme-name": wanted, **ini}
        else:
            stage.notes.append("Install adw-gtk-theme, so that GTK 3 apps take the colours too")
        if os.environ.get("GTK_THEME"):
            stage.notes.append("GTK_THEME is set in your environment and wins over themes. Remove it where you set it.")
        _set_ini(stage, "colours", ini, [stage.ctx.config / "gtk-3.0/settings.ini"])  # libadwaita wants no such lines

    def nearest_accent(self, accent: str) -> str:
        """By hue. Colours without much of one are 'slate'."""
        _, chroma, hue = c.oklch(accent)
        if chroma < 0.04:
            return "slate"
        return min(self.ACCENTS, key=lambda name: abs((c.oklch(self.ACCENTS[name])[2] - hue + 180) % 360 - 180))

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        found = []
        for version in VERSIONS:
            own, css = stage.read(self._own(stage.ctx, version)), self._css(stage.ctx, version)
            if own is None:
                continue
            found += [Problem(self.id, f"GTK {version[0]} stumbles over {text}", "Please report this.", fatal=False)
                      for text in css_errors(stage.ctx.runner, version, own)]
            if _never_closed((stage.read(css) or "").split("/* >>> onigiri")[0]):
                found.append(Problem(self.id, f"{stage.ctx.tilde(css)} has a comment or a {{ that is never closed, so GTK does "
                                     "not get to the new colours", "Close it, then apply again.", fatal=False))
        return found

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        """The file manager outlives its last window for a while. Opened again too soon, it is still the old one."""
        return ["Files goes on for about ten seconds after you close it, with the old colours. To end it at once: nautilus -q"
                ] if ctx.has("nautilus") else []

    def eject(self, stage: Stage) -> None:
        for version in VERSIONS:
            stage.remove_block(self._css(stage.ctx, version), "colours")
            if stage.exists(self._own(stage.ctx, version)):
                stage.delete(self._own(stage.ctx, version))
        _set_ini(stage, "colours", {})

    def sources(self, ctx: Ctx) -> Sources:
        files = [make(ctx, version) for version in VERSIONS for make in (self._css, self._own)]
        keys = ("color-scheme", "accent-color", "gtk-theme")
        return Sources(files + _ini_files(ctx), [("gsettings", f"{INTERFACE} {key}") for key in keys])


def _rgba(color: str, alpha: float) -> str:
    return "rgba({}, {}, {}, {:g})".format(*c.rgb(color), alpha)


def named_colors(theme: Theme) -> dict[str, dict[str, str]]:
    """Heading -> colour name -> value. The names are libadwaita's; adw-gtk3 knows the same ones."""
    background, surface, overlay, text = (theme[f"colors.{name}"] for name in ("background", "surface", "overlay", "text"))
    between = c.mix(background, surface, 0.5)
    shade, line = (0.36, _rgba(text, 0.1)) if theme.dark else (0.1, _rgba(text, 0.12))
    grounds = (background, between, surface, overlay)  # coloured text may stand on any of these

    def status(name: str, role: str) -> dict[str, str]:
        """The colour as text, as a filled area, and the text on that."""
        color = theme[f"colors.{role}"]
        return {f"{name}_color": theme.readable(f"colors.{role}", *grounds), f"{name}_bg_color": color,
                f"{name}_fg_color": theme.ink(color)}

    def area(name: str, fill: str, **more: str) -> dict[str, str]:
        return {f"{name}_bg_color": fill, f"{name}_fg_color": theme.readable("colors.text", fill),
                **{f"{name}_{k}_color": v for k, v in more.items()}}

    dark = _rgba("#000000", shade)
    return {
        "accent": status("accent", "accent"),
        "good, careful, bad": {**status("success", "success"), **status("warning", "warning"), **status("error", "error"),
                               **status("destructive", "error")},
        "windows": {**area("window", background), **area("view", between),
                    **area("headerbar", background, border=text, backdrop=background, shade=dark, darker_shade=dark)},
        "sidebars": {**area("sidebar", surface, backdrop=between, border=line, shade=dark),
                     **area("secondary_sidebar", between, backdrop=background, border=line, shade=dark)},
        "cards, dialogs, menus": {**area("card", surface, shade=dark), **area("dialog", background),
                                  **area("popover", overlay, shade=dark), **area("thumbnail", overlay),
                                  "shade_color": dark, "scrollbar_outline_color": _rgba(background, 0.6)},
    }


def stylesheet(theme: Theme, version: str) -> str:
    groups = named_colors(theme)
    lines = [f"/* {HEADER} */"]
    for heading, colors in groups.items():
        lines += ["", f"/* {heading} */", *(f"@define-color {name} {value};" for name, value in colors.items())]
    # Not left to the toolkit, because many a gtk.css has fixed colours for this, made for a dark or a light window
    lines += ["", "/* selected text, like in the terminal */",
              f"selection {{ background-color: {theme['terminal.selection_bg']}; color: {theme['terminal.selection_fg']}; }}"]
    if version == "3.0":
        lines += ["", "/* adw-gtk3 always writes white here, whatever the accent */",
                  "button.suggested-action:not(.flat):not(:disabled) { color: @accent_fg_color; }"]
    else:
        # Since 1.6 libadwaita paints with variables. It fills most of them from the names above, but makes these up itself.
        lines += ["", "/* the same for libadwaita 1.6 and later */", ":root {",
                  *(f"  --{name}-color: @{name}_color;" for name in ("accent", "success", "warning", "error", "destructive")),
                  "  --overview-bg-color: @sidebar_bg_color;", "  --overview-fg-color: @sidebar_fg_color;", "}"]
    return "\n".join(lines) + "\n"


def _never_closed(css: str) -> bool:
    rest = re.sub(r"/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", "", css, flags=re.S)
    return "/*" in rest or rest.count("{") > rest.count("}")


_PARSER = """
import sys, gi
version, path = sys.argv[1:]
gi.require_version("Gtk", version)
from gi.repository import Gtk
print("ready")
def report(provider, section, error):
    line = section.get_start_location().lines if version == "4.0" else section.get_start_line()
    print(f"line {line + 1}: {error.message}")
provider = Gtk.CssProvider()
provider.connect("parsing-error", report)
try:
    provider.load_from_path(path)
except Exception:
    pass  # GTK 3 raises the first error again after reporting it
"""


@lru_cache(maxsize=16)
def css_errors(runner: Runner, version: str, css: str) -> tuple[str, ...]:
    """What GTK itself says about a stylesheet. Nothing if there is no way to ask. Needs no screen."""
    with tempfile.TemporaryDirectory(prefix="onigiri-") as folder:
        path = Path(folder, "onigiri.css")
        path.write_text(css, encoding="utf-8")
        for python in dict.fromkeys((sys.executable, "/usr/bin/python3")):  # we may live in a venv without GTK
            result = runner.run([python, "-I", "-c", _PARSER, version, str(path)], effect=False, timeout=15,
                                env={"DISPLAY": "", "WAYLAND_DISPLAY": ""})
            if result.out.startswith("ready"):
                # GTK before 4.16 has no variables and says so. Harmless: it goes by the names above.
                return tuple(line for line in result.out.splitlines()[1:] if '"--' not in line)[:3]
    return ()


class Cursor(Target):
    id = "cursor"
    name = "Mouse cursor"
    section = "cursor"
    summary = "Cursor theme and size, for all apps."
    restart = "Programs that are already open may keep the old cursor until you reopen them."

    def _default(self, ctx: Ctx) -> Path:
        """Where X11 apps look when nobody tells them a cursor theme. First in libXcursor's search path."""
        return ctx.data / "icons" / "default" / "index.theme"

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has("gsettings") or ctx.has("niri") else "gsettings is not installed"

    def _theme(self, theme: Theme, ctx: Ctx) -> str | None:
        name = theme["cursor.theme"]
        return name if name in installed_cursor_themes(ctx) else None

    def render(self, theme: Theme, stage: Stage) -> None:
        name, size = self._theme(theme, stage.ctx), theme["cursor.size"]
        ini = {}
        if name:
            _gsetting(stage, "cursor-theme", gvariant(name))
            ini["gtk-cursor-theme-name"] = name
        if size:
            _gsetting(stage, "cursor-size", str(size))
            ini["gtk-cursor-theme-size"] = str(size)
        _set_ini(stage, "cursor", ini)
        path = self._default(stage.ctx)
        if name and (path.parent.is_symlink() or (path.parent / "cursors").is_dir()):
            stage.notes.append(f"{stage.ctx.tilde(path.parent)} is a cursor theme of its own, so some X11 apps keep that cursor")
        elif name:
            # At the start, because libXcursor takes the first Inherits line it finds
            stage.set_block(path, "cursor", f"[Icon Theme]\nName=Default\nInherits={name}", comment="#", at="start")
        else:
            stage.remove_block(path, "cursor")

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        name = theme["cursor.theme"]
        if not name or self._theme(theme, stage.ctx):
            return []
        return [_missing(self.id, "cursor theme", name, installed_cursor_themes(stage.ctx))]

    def eject(self, stage: Stage) -> None:
        _set_ini(stage, "cursor", {})
        stage.remove_block(self._default(stage.ctx), "cursor")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._default(ctx), *_ini_files(ctx)],
                       [("gsettings", f"{INTERFACE} cursor-theme"), ("gsettings", f"{INTERFACE} cursor-size")])


class Icons(Target):
    id = "icons"
    name = "Icons"
    section = "icons"
    summary = "Icon theme of file managers, launchers and the bar."

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has("gsettings") else "gsettings is not installed"

    def render(self, theme: Theme, stage: Stage) -> None:
        name = theme["icons.theme"]
        if name and name in installed_icon_themes(stage.ctx):
            _gsetting(stage, "icon-theme", gvariant(name))
            _set_ini(stage, "icons", {"gtk-icon-theme-name": name})
        else:
            _set_ini(stage, "icons", {})

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        name, installed = theme["icons.theme"], installed_icon_themes(stage.ctx)
        return [_missing(self.id, "icon theme", name, installed)] if name and name not in installed else []

    def eject(self, stage: Stage) -> None:
        _set_ini(stage, "icons", {})

    def sources(self, ctx: Ctx) -> Sources:
        return Sources(_ini_files(ctx), [("gsettings", f"{INTERFACE} icon-theme")])


class Fonts(Target):
    id = "fonts"
    name = "Fonts"
    section = "fonts"
    summary = "The font of menus, buttons and labels, and the one apps use for code. Terminals have their own setting."
    # gsettings key -> theme settings for family and size, and GNOME's own default
    KEYS = {"font-name": ("fonts.ui", "fonts.ui_size", "Adwaita Sans 11"),
            "document-font-name": ("fonts.ui", "fonts.ui_size", "Adwaita Sans 11"),
            "monospace-font-name": ("fonts.mono", "fonts.mono_size", "Adwaita Mono 11")}

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has("gsettings") else "gsettings is not installed"

    def _font(self, theme: Theme, stage: Stage, key: str) -> str | None:
        """'Family 11'. What the theme does not say, family or size, stays as it is now."""
        family_key, size_key, default = self.KEYS[key]
        family, size = theme[family_key], theme[size_key]
        if family and not font_installed(stage.ctx, family):
            family = None
        if not family and not size:
            return None
        now = plain(stage.get_setting("gsettings", f"{INTERFACE} {key}")) or default
        old_family, old_size = re.fullmatch(r"(.*?),?(?:\s+(\d+(?:\.\d+)?))?", now.strip(), re.S).groups()
        return f"{family or old_family} {size or float(old_size or 11):g}"

    def render(self, theme: Theme, stage: Stage) -> None:
        for key in self.KEYS:
            font = self._font(theme, stage, key)
            if font:
                _gsetting(stage, key, gvariant(font))
        ui = self._font(theme, stage, "font-name")
        _set_ini(stage, "fonts", {"gtk-font-name": ui} if ui else {})

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        return [_missing(self.id, "font", theme[key], installed_fonts(stage.ctx)) for key in ("fonts.ui", "fonts.mono")
                if theme[key] and not font_installed(stage.ctx, theme[key])]

    def eject(self, stage: Stage) -> None:
        _set_ini(stage, "fonts", {})

    def sources(self, ctx: Ctx) -> Sources:
        return Sources(_ini_files(ctx), [("gsettings", f"{INTERFACE} {key}") for key in self.KEYS])


class Qt(Target):
    """qt5ct and qt6ct take a palette file. KDE apps outside of Plasma read their colours from kdeglobals.

    Both formats merge sections of the same name and let the last value win, so a marked block at the end is enough. Both
    programs drop comments when they save. The marks are then gone and our values have become theirs; eject knows that.
    """

    id = "qt"
    name = "Qt and KDE apps"
    section = "colors"
    summary = "Colours of Qt apps through qt5ct, qt6ct or KDE's own settings."
    restart = "Qt apps that are already open show the new colours when you reopen them."
    TOOLS = ("qt5ct", "qt6ct")

    def _config(self, ctx: Ctx, tool: str) -> Path:
        return ctx.config / tool / f"{tool}.conf"

    def _scheme(self, ctx: Ctx, tool: str) -> Path:
        return ctx.config / tool / "colors" / "onigiri.conf"

    def _kde(self, ctx: Ctx) -> Path:
        return ctx.config / "kdeglobals"

    def _uses_kde_colors(self, ctx: Ctx) -> bool:
        return b"[Colors:" in (fsio.read_bytes(self._kde(ctx)) or b"")

    def detect(self, ctx: Ctx) -> str | None:
        if ctx.has(*self.TOOLS):
            return None
        if self._uses_kde_colors(ctx):
            return noctalia.does_itself(ctx, "kcolorscheme", "KDE apps")
        if os.environ.get("QT_QPA_PLATFORMTHEME", "").startswith("gtk"):
            return "Qt apps follow GTK here, so there is nothing else to do"
        return "neither qt6ct nor KDE's colour settings are in use"

    def render(self, theme: Theme, stage: Stage) -> None:
        ctx = stage.ctx
        icons = theme["icons.theme"] if theme["icons.theme"] in installed_icon_themes(ctx) else None
        for tool in self.TOOLS:
            if ctx.has(tool):
                scheme = self._scheme(ctx, tool)
                stage.write(scheme, qt_palette(theme))
                lines = ["[Appearance]", f"color_scheme_path={scheme}", "custom_palette=true"]
                lines += [f"icon_theme={icons}"] if icons else []
                stage.set_block(self._config(ctx, tool), "colours", "\n".join(lines), comment=";")
        if noctalia.does_itself(ctx, "kcolorscheme", "KDE apps"):
            stage.remove_block(self._kde(ctx), "colours")
        elif b"[Colors:" in (stage.read_bytes(self._kde(ctx)) or b""):
            stage.set_block(self._kde(ctx), "colours", kde_colors(theme), comment="#")

    def eject(self, stage: Stage) -> None:
        for tool in self.TOOLS:
            scheme, config = self._scheme(stage.ctx, tool), self._config(stage.ctx, tool)
            if stage.exists(scheme):
                stage.delete(scheme)
            stage.remove_block(config, "colours")
            text = stage.read(config)
            if text and str(scheme) in text:  # saved by qt6ct since, without our marks
                text = re.sub(rf"^color_scheme_path\s*=\s*{re.escape(str(scheme))}\r?\n?", "", text, flags=re.M)
                stage.write(config, re.sub(r"^(custom_palette\s*=\s*)true", r"\1false", text, flags=re.M))
        stage.remove_block(self._kde(stage.ctx), "colours")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([make(ctx, tool) for tool in self.TOOLS for make in (self._config, self._scheme)] + [self._kde(ctx)])


def qt_palette(theme: Theme) -> str:
    """QPalette's roles in their order, 21 of them in Qt 5 and one more in Qt 6. qt5ct ignores the last."""
    background, surface, overlay, border, accent, on_accent = (theme[f"colors.{n}"] for n in (
        "background", "surface", "overlay", "border", "accent", "accent_text"))
    text, link, quiet = (theme.readable(f"colors.{name}", surface, background) for name in ("text", "secondary", "muted"))
    visited = c.fit(c.mix(link, quiet, 0.5), surface, background)

    def row(words: str, fill: str, on_fill: str) -> str:
        on_button = c.ensure_contrast(words, overlay)
        roles = [words, overlay, c.mix(overlay, border, 0.7), overlay, background, surface,  # WindowText Button Light..Mid
                 words, text, on_button, c.mix(background, surface, 0.5), background, "#000000",  # Text.. ButtonText Base..
                 fill, on_fill, link, visited, surface, background,  # Highlight.. Link.. AlternateBase, unused
                 overlay, c.ensure_contrast(text, overlay), quiet, fill]  # ToolTipBase ToolTipText PlaceholderText Accent
        return ", ".join("#ff" + c.bare(color) for color in roles)

    normal, disabled = row(text, accent, on_accent), row(quiet, border, theme.readable("colors.text", border))
    return (f"; {HEADER}\n[ColorScheme]\nactive_colors={normal}\ndisabled_colors={disabled}\n"
            f"inactive_colors={normal}\n")


def kde_colors(theme: Theme) -> str:
    """The colour groups of a KDE colour scheme."""
    background, surface, overlay, accent = (theme[f"colors.{n}"] for n in ("background", "surface", "overlay", "accent"))

    def group(name: str, fill: str, other: str) -> list[str]:
        on = {key: theme.readable(f"colors.{role}", fill, other) for key, role in {
            "Active": "accent", "Inactive": "subtext", "Link": "secondary", "Visited": "secondary", "Negative": "error",
            "Neutral": "warning", "Positive": "success"}.items()}
        values = {"BackgroundNormal": fill, "BackgroundAlternate": other,
                  "ForegroundNormal": theme.ink(fill) if fill == accent else theme.readable("colors.text", fill, other),
                  **{f"Foreground{key}": color for key, color in on.items()},
                  "DecorationFocus": accent, "DecorationHover": accent}
        return [f"[Colors:{name}]", *("{}={},{},{}".format(key, *c.rgb(color)) for key, color in values.items()), ""]

    between = c.mix(background, surface, 0.5)
    groups = [("Window", background, surface), ("View", between, surface), ("Button", overlay, surface),
              ("Selection", accent, accent), ("Tooltip", overlay, surface), ("Complementary", surface, background),
              ("Header", background, surface), ("Header][Inactive", background, surface)]  # windows without focus
    return "\n".join(line for args in groups for line in group(*args)).rstrip()


TARGETS: tuple[Target, ...] = (Gtk(), Cursor(), Icons(), Fonts(), Qt())
