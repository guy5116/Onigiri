"""Notifications, bars and lock screens: mako, dunst, SwayNC, Waybar, wlogout and swaylock.

hyprlock is left out on purpose. Its colours live inside each widget, a second widget block adds a second widget instead
of restyling the first, and a lock screen that does not start leaves the session open.
"""

from __future__ import annotations

import os
import re
import signal
from collections.abc import Sequence
from pathlib import Path

from onigiri import color as c
from onigiri import fsio
from onigiri.ctx import Ctx
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets.apps import App, poke, running
from onigiri.targets.base import HEADER, Sources, Target
from onigiri.theme import Theme

SYSTEM = Path("/etc")  # where packages put the configs that a config of your own replaces


def rgba(color: str, alpha: float) -> str:
    return "rgba({}, {}, {}, {:g})".format(*c.rgb(color), alpha)


def font(theme: Theme) -> str | None:
    """As Pango wants it: 'Inter 11'."""
    return f"{theme['fonts.ui']} {theme['fonts.ui_size'] or 11:g}" if theme["fonts.ui"] else None


def lines(**settings: object) -> str:
    """key=value lines, without those that are None."""
    return "".join(f"{key.replace('_', '-')}={value}\n" for key, value in settings.items() if value is not None)


class Mako(App):
    id = "mako"
    name = "mako"
    section = "notifications"
    summary = "Colours of notifications, by urgency."
    fields = (
        Field("notifications.radius", "int", "Round corners", "How round notifications are.", min=0, max=40, unit="px"),
        Field("notifications.border_width", "int", "Border width", min=0, max=12, unit="px"),
    )

    def _config(self, stage: Stage) -> Path:
        """The one that mako reads."""
        old = stage.ctx.home / ".mako/config"
        return old if stage.exists(old) else self.folder(stage.ctx) / "config"

    def render(self, theme: Theme, stage: Stage) -> None:
        own = self.folder(stage.ctx) / "onigiri"
        surface = theme["colors.surface"]
        text = theme.readable("colors.text", surface)
        progress = c.ensure_contrast(c.mix(surface, theme["colors.accent"], 0.35), text)  # it is behind the text

        def urgency(name: str, border: str) -> str:
            return f"\n[urgency={name}]\n" + lines(
                background_color=surface, text_color=text, border_color=border, progress_color=f"over {progress}",
                font=font(theme), border_size=theme["notifications.border_width"], border_radius=theme["notifications.radius"])

        # As sections, because those win over the general options of your config wherever they are, while your own
        # sections still win over these.
        stage.write(own, f"# {HEADER}\n" + urgency("low", theme["colors.border"]) + urgency("normal", theme["colors.accent"])
                    + urgency("critical", theme["colors.error"]))
        # At the start, because after the first [section] an include is an error
        stage.set_block(self._config(stage), "colors", f"include={stage.ctx.tilde(own)}", comment="#", at="start")

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        if running(ctx, "mako"):  # makoctl would start it
            ctx.runner.run(["makoctl", "reload"])
        return []

    def eject(self, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        for path in (stage.ctx.home / ".mako/config", folder / "config"):
            stage.remove_block(path, "colors")
        if stage.exists(folder / "onigiri"):
            stage.delete(folder / "onigiri")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([ctx.home / ".mako/config", self.folder(ctx) / "config", self.folder(ctx) / "onigiri"])


class Dunst(App):
    """dunst reads every .conf in dunstrc.d by itself, but only next to a dunstrc of your own. That one replaces the packaged
    dunstrc, so if you have none yet, it starts as a copy of that."""

    id = "dunst"
    name = "dunst"
    section = "notifications"
    summary = "Colours of notifications, by urgency."

    def _own(self, ctx: Ctx) -> Path:
        return self.folder(ctx) / "dunstrc.d/90-onigiri.conf"

    @staticmethod
    def _packaged() -> str:
        """The dunstrc that dunst reads as long as you have none."""
        folders = [Path(d) for d in os.environ.get("XDG_CONFIG_DIRS", "").split(":") if d.startswith("/")] or [SYSTEM / "xdg"]
        found = (fsio.read_bytes(folder / "dunst/dunstrc") for folder in (*folders, SYSTEM))
        return next(filter(None, found), b"").decode("utf-8", "replace")

    def render(self, theme: Theme, stage: Stage) -> None:
        rc, surface = self.folder(stage.ctx) / "dunstrc", theme["colors.surface"]
        if stage.remove_block(rc, "start") or not stage.exists(rc):
            if not stage.exists(rc):
                stage.write(rc, self._packaged())
            stage.set_block(rc, "start", "# This file is yours to change. It began as a copy of the packaged one, which dunst no "
                            "longer reads.\n# The colours are in dunstrc.d.", comment="#", at="start")
        shape = {"font": f'"{font(theme)}"' if font(theme) else None, "frame_width": theme["notifications.border_width"],
                 "corner_radius": theme["notifications.radius"], "separator_color": "frame"}

        def urgency(name: str, frame: str) -> str:
            return (f'\n[urgency_{name}]\n    background = "{surface}"\n'
                    f'    foreground = "{theme.readable("colors.text", surface)}"\n'
                    f'    frame_color = "{frame}"\n    highlight = "{theme.readable("colors.accent", surface, ratio=3)}"\n')

        stage.write(self._own(stage.ctx), f"# {HEADER}\n\n[global]\n"
                    + "".join(f"    {key} = {value}\n" for key, value in shape.items() if value is not None)
                    + urgency("low", theme["colors.border"]) + urgency("normal", theme["colors.accent"])
                    + urgency("critical", theme["colors.error"]))

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        if running(ctx, "dunst") and not ctx.runner.run(["dunstctl", "reload"]).ok:
            return ["dunst shows the new colours after it is restarted."]
        return []

    def eject(self, stage: Stage) -> None:
        rc = self.folder(stage.ctx) / "dunstrc"
        if stage.remove_block(rc, "start") and stage.read(rc) == self._packaged():
            stage.delete(rc)
        if stage.exists(self._own(stage.ctx)):
            stage.delete(self._own(stage.ctx))

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx) / "dunstrc", self.folder(ctx) / "dunstrc.d"])


class Styled(App):
    """Programs with a GTK style sheet, which can import ours at the end, where it wins."""

    sheets = ("style.css",)
    system = ""  # the packaged sheet, if a sheet of your own replaces it instead of adding to it

    def css(self, theme: Theme, person: str) -> str:
        """Our rules. `person` is the sheet they are added to."""
        raise NotImplementedError

    def render(self, theme: Theme, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        sheets = [folder / name for name in self.sheets if stage.exists(folder / name)] or [folder / "style.css"]
        person = "\n".join(stage.read(path) or "" for path in sheets)
        stage.write(folder / "onigiri.css", f"/* {HEADER} */\n\n{self.css(theme, person)}")
        for path in sheets:
            block = stage.get_block(path, "colors")
            packaged = SYSTEM / self.system
            alone = block is None and not stage.exists(path) or f'@import url("file://{packaged}");' in (block or "")
            imports = [f'@import url("file://{packaged}");'] if self.system and alone and packaged.is_file() else []
            stage.set_block(path, "colors", "\n".join([*imports, '@import url("onigiri.css");']), comment="/*")

    def eject(self, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        for name in self.sheets:
            stage.remove_block(folder / name, "colors")
        if stage.exists(folder / "onigiri.css"):
            stage.delete(folder / "onigiri.css")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx) / name for name in (*self.sheets, "onigiri.css")])


class SwayNC(Styled):
    id = "swaync"
    name = "SwayNC"
    section = "notifications"
    summary = "Colours of notifications and the control center."
    # The packaged sheet is always loaded first, so it needs no import

    def css(self, theme: Theme, person: str) -> str:
        bg, surface, overlay = theme["colors.background"], theme["colors.surface"], theme["colors.overlay"]
        border = theme["colors.border"]
        text = theme.readable("colors.text", bg, surface, overlay, border)
        width, radius = theme["notifications.border_width"], theme["notifications.radius"]
        colors = {"cc-bg": bg, "noti-border-color": border, "noti-bg-darker": bg, "noti-bg-hover": overlay,
                  "noti-bg-focus": overlay, "noti-close-bg": overlay, "noti-close-bg-hover": border, "text-color": text,
                  "text-color-disabled": theme.readable("colors.muted", bg, surface), "bg-selected": theme["colors.accent"]}
        extra = {"noti-bg": ", ".join(map(str, c.rgb(surface))), "noti-bg-alpha": "1",
                 "border": None if width is None else f"{width}px solid {border}",
                 "border-radius": None if radius is None else f"{radius}px"}
        shape = "" if width is None else f"  border: {width}px solid {border};\n"
        shape += "" if radius is None else f"  border-radius: {radius}px;\n"
        old = {**colors, "noti-bg": surface, "noti-bg-opaque": surface, "noti-bg-hover-opaque": overlay}
        return (":root {\n" + "".join(f"  --{k}: {v};\n" for k, v in {**colors, **extra}.items() if v is not None) + "}\n\n"
                "/* The same for sheets made for older versions */\n"
                + "".join(f"@define-color {k} {v};\n" for k, v in old.items()) + f"""
/* For sheets that set their own colours */
.notification-row .notification-background .notification {{
  background: {surface};
  border-color: {border};
{shape}}}

.notification-row .notification-background .notification.critical {{
  border-color: {theme["colors.error"]};
}}

.notification-row .notification-background .notification .notification-default-action {{
  color: {text};
}}

.control-center {{
  background: {bg};
  color: {theme["colors.text"]};
}}
""")

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        if running(ctx, "swaync"):  # the client would start it
            ctx.runner.run(["swaync-client", "--reload-css"])
        return []


class Waybar(Styled):
    """Waybar does not start with a broken sheet, so this one uses nothing but plain GTK 3 rules."""

    id = "waybar"
    name = "Waybar"
    section = "bar"
    summary = "Colours of the bar. Your layout, spacing and fonts stay."
    sheets = ("style.css", "style-dark.css", "style-light.css")
    system = "xdg/waybar/style.css"

    # Bars that are invisible themselves and show their modules as separate pills
    _PILLS = re.compile(r"window#waybar\s*\{[^}]*\bbackground(-color)?\s*:\s*"
                        r"(transparent|none|rgba\([^)]*,\s*0?\.?0*\s*\)|alpha\([^)]*,\s*0?\.?0*\s*\))")

    def css(self, theme: Theme, person: str) -> str:
        get = lambda name: theme[f"colors.{name}"]  # noqa: E731
        pills = bool(self._PILLS.search(person))
        bg, text = get("background"), get("text")

        def state(names: str, role: str) -> str:
            rule = ",\n".join(f"window#waybar {name}" for name in names.split(", "))
            return f"{rule} {{\n  color: {theme.readable(f'colors.{role}', bg)};\n}}\n"

        def alarm(name: str) -> str:
            return f"window#waybar {name} {{\n  background: {get('error')};\n  color: {c.text_on(get('error'), bg, text)};\n}}\n"

        roles = ("background", "surface", "overlay", "border", "text", "subtext", "muted", "accent", "accent_text", "secondary",
                 "success", "warning", "error", "info")
        names = "".join(f"@define-color {role} {get(role)};\n" for role in roles)
        window = "" if pills else f"window#waybar {{\n  background: {bg};\n  border-color: {get('border')};\n}}\n\n"
        return f"""/* For your own rules, for example: color: @accent; */
{names}
{window}window#waybar {{
  color: {text};
}}

window#waybar .module {{
  background: {bg if pills else "transparent"};
  color: {text};
}}

/* Workspaces */
window#waybar #workspaces button {{
  background: transparent;
  color: {theme.readable("colors.subtext", bg)};
}}

window#waybar #workspaces button:hover {{
  background: {get("overlay")};
  color: {theme.readable("colors.text", get("overlay"))};
}}

window#waybar #workspaces button.active,
window#waybar #workspaces button.focused {{
  background: {get("accent")};
  color: {get("accent_text")};
}}

window#waybar #workspaces button.urgent {{
  background: {get("error")};
  color: {c.text_on(get("error"), bg, text)};
}}

window#waybar button label {{
  color: inherit;
}}

/* States */
{state("#battery.charging, #battery.plugged, #idle_inhibitor.activated", "success")}
{state("#battery.warning, #cpu.warning, #memory.warning, #disk.warning", "warning")}
{state("#network.disconnected, #pulseaudio.muted, #wireplumber.muted, #mpd.stopped, #mpd.disconnected", "muted")}
{alarm("#battery.critical:not(.charging)")}
{alarm("#temperature.critical")}
/* Tooltips and menus */
tooltip, menu {{
  background: {get("surface")};
  border: 1px solid {get("border")};
}}

tooltip label, menu menuitem {{
  color: {theme.readable("colors.text", get("overlay"))};
}}

menu menuitem:hover {{
  background: {get("overlay")};
}}
"""

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        poke(ctx, "waybar", signal.SIGUSR2)
        return []


class Wlogout(Styled):
    id = "wlogout"
    name = "wlogout"
    section = "bar"
    summary = "Colours of the logout screen."
    system = "wlogout/style.css"

    def css(self, theme: Theme, person: str) -> str:
        bg, text = theme["colors.background"], theme["colors.text"]
        # The icons that come with wlogout are white, so the buttons stay dark in light themes too
        button = theme["colors.surface"] if theme.dark else c.mix(text, bg, 0.1)
        label, hover = c.ensure_contrast(c.readable_on(button, text, bg), button), c.mix(button, theme["colors.accent"], 0.35)
        return f"""window {{
  background-color: {rgba(bg, 0.92)};
}}

button {{
  background-color: {button};
  border-color: {theme["colors.border"]};
  color: {label};
}}

button:hover, button:focus, button:active {{
  background-color: {hover};
  border-color: {theme["colors.accent"]};
  color: {c.ensure_contrast(label, hover)};
}}
"""


class Swaylock(App):
    """Only options that every swaylock since 1.4 and swaylock-effects know, because it might not lock with others.

    There is no way to check the file with swaylock itself: it has no dry run, it locks.
    """

    id = "swaylock"
    name = "swaylock"
    section = "bar"
    summary = "Colours of the lock screen. A picture you have set stays."

    def _config(self, stage: Stage) -> Path:
        old = stage.ctx.home / ".swaylock/config"
        return old if stage.exists(old) else self.folder(stage.ctx) / "config"

    def render(self, theme: Theme, stage: Stage) -> None:
        path, system = self._config(stage), SYSTEM / "swaylock/config"
        if not stage.exists(path) and system.is_file():
            stage.notes.append(f"swaylock was left alone: it uses {system}, which a config of your own would replace. "
                               f"Copy it to {stage.ctx.tilde(path)} to have it themed.")
            return
        bg, surface, text = theme["colors.background"], theme["colors.surface"], theme["colors.text"]
        rings = {"": theme["colors.border"], "clear-": theme["colors.warning"], "ver-": theme["colors.info"],
                 "wrong-": theme["colors.error"]}
        out = [f"color={c.bare(bg)}"]
        for state, ring in rings.items():
            out += [f"inside-{state}color={c.bare(surface)}", f"ring-{state}color={c.bare(ring)}",
                    f"line-{state}color=00000000",
                    f"text-{state}color={c.bare(c.ensure_contrast(ring if state else text, surface))}"]
        out += [f"key-hl-color={c.bare(theme['colors.accent'])}", f"bs-hl-color={c.bare(theme['colors.error'])}",
                "separator-color=00000000"]
        # At the end: swaylock goes through the lines in order and the last one counts
        stage.set_block(path, "colors", "\n".join(out), comment="#")

    def eject(self, stage: Stage) -> None:
        for path in (stage.ctx.home / ".swaylock/config", self.folder(stage.ctx) / "config"):
            stage.remove_block(path, "colors")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([ctx.home / ".swaylock/config", self.folder(ctx) / "config"])


TARGETS: tuple[Target, ...] = (Mako(), Dunst(), SwayNC(), Waybar(), Wlogout(), Swaylock())
