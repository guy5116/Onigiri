"""Terminal emulators: kitty, Alacritty, foot, Ghostty and WezTerm.

Each gets a file of its own next to its config, and one include. What wins differs from app to app:
  kitty, foot   the last line counts, so the include goes to the end; lines you add below it overrule the theme
  Ghostty       included files are read after everything else, wherever the include stands
  Alacritty     the main file wins over its imports, so settings there that would hide the theme are switched off
  WezTerm       a Lua function that is called just before `return config`
"""

from __future__ import annotations

import json
import os
import re
import signal
import tempfile
import tomllib
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from onigiri import color as c
from onigiri import fsio
from onigiri.ctx import Ctx
from onigiri.errors import TargetError
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.theme import Theme

ANSI = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")

TERMINAL_FIELDS = (
    Field("terminal.blur", "bool", "Blur behind",
          "Blur what shines through. Needs an opacity below 1 and some battery. kitty, foot and Ghostty."),
    Field("terminal.min_contrast", "float", "Minimum contrast",
          "Text that is hard to read is made lighter or darker. 1 is off, 4.5 reads well. kitty and Ghostty.",
          min=1, max=21, advanced=True),
    Field("terminal.cursor_trail", "bool", "Cursor trail", "The cursor draws a trail when it jumps. kitty only."),
    Field("terminal.tab_style", "enum", "Tab shape", "kitty only.",
          choices=("fade", "slant", "separator", "powerline", "hidden")),
)


# ---- shared by several apps, launchers included
def points(pixels: float) -> float:
    """kitty and Ghostty measure padding in points: 72 to the inch, where desktops count 96 pixels."""
    return pixels * 72 / 96


def groups(*parts: tuple[str, list[str]]) -> str:
    """Titled groups of lines, empty ones left out."""
    return "\n".join(f"# {title}\n" + "\n".join(lines) + "\n" for title, lines in parts if lines)


def ini_value(text: str, key: str, section: str = "main") -> str | None:
    """What a foot.ini or fuzzel.ini says for one key. The last one counts; lines before any [section] are [main]."""
    found, current = None, "main"
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
        elif current == section and not line.startswith("#"):
            name, equals, value = line.partition("=")
            if equals and name.strip() == key:
                found = value.strip()
    return found


def font_pattern(now: str | None, default: str, font: str | None, size: float | None) -> str:
    """foot and fuzzel keep family and size in one option ("Iosevka:size=11, Noto Emoji"), so what the theme does not
    set comes from the existing value."""
    first, *fallbacks = [part.strip() for part in (now or default).split(",")]
    family, *options = first.split(":")
    sizes = [o for o in options if o.startswith(("size=", "pixelsize="))]
    if font:
        family, options = font, sizes
    if size:
        options = [o for o in options if o not in sizes] + [f"size={size:g}"]
    return ", ".join([":".join([family, *options]), *fallbacks])


def check_ini(target: Target, stage: Stage, program: str, ours: Path, main: Path) -> list[Problem]:
    """foot and fuzzel refuse to start with a mistake in their config, so let them look first: at our file, which has to
    be right, and at yours, which may have had a mistake all along."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="onigiri-") as folder:
        copy = Path(folder) / ours.name
        copy.write_text(stage.read(ours) or "")
        text = stage.read(main) or ""
        own = Path(folder) / main.name
        own.write_text(text.replace(f"include={stage.ctx.tilde(ours)}", f"include={copy}"))
        for path, fatal in ((copy, True), (own, False)):
            result = stage.ctx.runner.run([program, "--check-config", f"--config={path}"], effect=False, timeout=5)
            if result.code == 127:
                return []
            if not result.ok:
                errors = [line.partition("err:")[2].strip() for line in result.err.splitlines() if "err:" in line]
                said = (errors or [result.err.strip() or f"exit code {result.code}"])[-1]
                said = re.sub(r"^\S+\.c:\d+: ", "", said).replace(str(path), stage.ctx.tilde(ours if fatal else main))
                if fatal:
                    return [Problem(target.id, f"this {target.name} does not accept the theme: {said[:200]}",
                                    f"Update {target.name}, or leave it out with --skip {target.id}.")]
                problems.append(Problem(target.id, f"{target.name} already had a problem: {said[:200]}",
                                        f"Fix it in {stage.ctx.tilde(main)}.", fatal=False))
    return problems


def stay_below(stage: Stage, path: Path, name: str, pattern: str) -> None:
    """Take our block out if the pattern matches somewhere below it, so that set_block puts it back at the end. For theme
    pickers that add their choice to the end of a config, where it would win."""
    marks = re.search(rf">>> onigiri {name}\b", text := stage.read(path) or "")
    if marks and re.search(pattern, text[marks.end():], re.M):
        stage.remove_block(path, name)


def _listens(process: Path, programs: Sequence[str], number: int) -> bool:
    """Whether /proc/<pid> is one of these programs, runs as you, and handles the signal instead of dying from it."""
    try:
        if process.stat().st_uid != os.getuid():
            return False
        program = os.readlink(process / "exe").removesuffix(" (deleted)")  # updated since it was started
        status = dict(line.split(":\t", 1) for line in (process / "status").read_text().splitlines() if ":\t" in line)
        # kitty blocks the signals it wants and reads them from a queue; others catch them
        handled = int(status["SigCgt"], 16) | int(status["SigBlk"], 16)
    except (OSError, ValueError, KeyError):
        return False
    return Path(program).name in programs and bool(handled >> (number - 1) & 1)


def signal_programs(ctx: Ctx, programs: Sequence[str], number: int, proc: Path = Path("/proc")) -> int:
    """Send a signal to every running copy of a program. Returns how many got it.

    Goes by the program file behind a process, not by its name, and only if it is waiting for this signal: short-lived
    helpers such as `kitty +runpy` would be killed by it. The pidfd makes sure that the process that was looked at is the
    one that gets the signal.
    """
    if ctx.sandbox:
        return 0
    count = 0
    for process in proc.iterdir():
        if not process.name.isdigit():
            continue
        try:
            fd = os.pidfd_open(int(process.name))
        except OSError:
            continue
        try:
            if _listens(process, programs, number):
                signal.pidfd_send_signal(fd, number)
                count += 1
        except OSError:
            pass
        finally:
            os.close(fd)
    return count


class _Terminal(Target):
    """An app with one folder below ~/.config, a main file there, and a file of ours that it includes."""

    section = "terminal"
    program = ""
    own_name = ""

    def folder(self, ctx: Ctx) -> Path:
        return ctx.config / self.id

    def own(self, ctx: Ctx) -> Path:
        return self.folder(ctx) / self.own_name

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has(self.program) else f"{self.name} is not installed"

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx)])


# ---- kitty
_KITTY_CHECK = """
import json, sys
from kitty.conf import utils
utils.geninclude = lambda path: []  # reading the config must not start the programs it names
from kitty.config import load_config
bad = []
load_config(sys.argv[1], accumulate_bad_lines=bad)
print(json.dumps([[b.file or "", b.number, str(b.exception)] for b in bad]))
"""


class Kitty(_Terminal):
    id = "kitty"
    name = "kitty"
    program = "kitty"
    own_name = "onigiri.conf"
    summary = "Colours, tabs and borders; font, padding, opacity and cursor if the theme sets them."
    fields = TERMINAL_FIELDS

    def folder(self, ctx: Ctx) -> Path:
        value = os.environ.get("KITTY_CONFIG_DIRECTORY", "")
        return Path(value) if value.startswith("/") and not ctx.sandbox else ctx.config / "kitty"

    def render(self, theme: Theme, stage: Stage) -> None:
        main = self.folder(stage.ctx) / "kitty.conf"
        stay_below(stage, main, self.id, "^# BEGIN_KITTY_THEME")  # from `kitten themes`
        stage.write(self.own(stage.ctx), self.config(theme))
        stage.set_block(main, self.id, f"include {self.own_name}", comment="#")
        self._notes(theme, stage, stage.read(main) or "")

    def config(self, theme: Theme) -> str:
        t = theme.get
        background, accent, overlay = t("terminal.background"), t("colors.accent"), t("colors.overlay")

        def line(key: str, value: Any) -> str:
            return f"{key:<27} {value}"

        def optional(key: str, setting: str, show=lambda v: f"{v:g}") -> list[str]:
            return [] if t(setting) is None else [line(key, show(t(setting)))]

        font = [line("font_family", t("terminal.font")), line("bold_font", "auto"), line("italic_font", "auto"),
                line("bold_italic_font", "auto")] if t("terminal.font") else []
        padding = [line("single_window_padding_width", "-1")] if t("terminal.padding") is not None else []
        top = f"# vim:ft=kitty\n# {HEADER}\n# To overrule single settings, add them to kitty.conf below the include.\n\n"
        return top + groups(
            ("Base", [line("foreground", t("terminal.foreground")), line("background", background),
                      line("selection_foreground", t("terminal.selection_fg")),
                      line("selection_background", t("terminal.selection_bg")),
                      line("url_color", c.ensure_contrast(t("colors.secondary"), background, 3))]),
            ("Cursor", [line("cursor", t("terminal.cursor")), line("cursor_text_color", t("terminal.cursor_text")),
                        line("cursor_trail_color", t("terminal.cursor")),
                        *optional("cursor_shape", "terminal.cursor_shape", str),
                        *optional("cursor_blink_interval", "terminal.cursor_blink", lambda on: "0.5" if on else "0"),
                        *optional("cursor_trail", "terminal.cursor_trail", lambda on: "1" if on else "0")]),
            ("Text", [*font, *optional("font_size", "terminal.font_size"),
                      *optional("text_fg_override_threshold", "terminal.min_contrast", lambda ratio: f"{ratio:g} ratio")]),
            ("Window", [line("active_border_color", accent), line("inactive_border_color", t("colors.border")),
                        line("bell_border_color", t("colors.warning")), line("wayland_titlebar_color", "background"),
                        *optional("background_opacity", "terminal.opacity"),
                        *optional("background_blur", "terminal.blur", lambda on: "20" if on else "0"),
                        *optional("window_padding_width", "terminal.padding", lambda px: f"{points(px):g}"), *padding]),
            ("Tabs", [*optional("tab_bar_style", "terminal.tab_style", str),
                      line("active_tab_foreground", t("colors.accent_text")), line("active_tab_background", accent),
                      line("inactive_tab_foreground", c.ensure_contrast(t("colors.subtext"), overlay, 4.5)),
                      line("inactive_tab_background", overlay),
                      line("tab_bar_background", "none"), line("tab_bar_margin_color", "none")]),
            ("Marks", [f for i, colour in enumerate((accent, t("colors.secondary"), t("colors.warning")), 1)
                       for f in (line(f"mark{i}_foreground", c.readable_on(colour)), line(f"mark{i}_background", colour))]),
            *((name.capitalize(), [line(f"color{i}", theme.ansi[i]), line(f"color{i + 8}", theme.ansi[i + 8])])
              for i, name in enumerate(ANSI)))

    def _notes(self, theme: Theme, stage: Stage, text: str) -> None:
        """Things in kitty's config that keep a setting of the theme from showing."""
        automatic = [name for name in ("dark-theme.auto.conf", "light-theme.auto.conf", "no-preference-theme.auto.conf")
                     if stage.exists(self.folder(stage.ctx) / name)]
        if automatic:
            stage.notes.append(f"kitty takes its colours from {' and '.join(automatic)}, whatever else is set. "
                               "Delete these files to see the theme.")
        shape, integration = theme.get("terminal.cursor_shape"), _kitty_values(text, "shell_integration") or ["enabled"]
        if shape not in (None, "beam") and not {"no-cursor", "disabled"} & set(integration[-1].split()):
            stage.notes.append(f"kitty shows a thin cursor at the prompt instead of the {shape}. "
                               "Add no-cursor to shell_integration in kitty.conf to change that.")
        if theme.get("terminal.font"):
            for value in _kitty_values(text, "symbol_map"):
                ranges, _, font = value.partition(" ")
                if any(int(low, 16) <= ord("a") <= int(high or low, 16)
                       for low, high in re.findall(r"U\+([0-9a-fA-F]+)(?:-U\+([0-9a-fA-F]+))?", ranges)):
                    stage.notes.append(f"A symbol_map in kitty.conf draws normal letters in {font.strip()}, "
                                       "so the theme's font hardly shows.")

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        folder = self.folder(stage.ctx)
        with tempfile.TemporaryDirectory(prefix="onigiri-") as copy:
            staged = {name: stage.read_bytes(folder / name) or b"" for name in ("kitty.conf", self.own_name)}
            for entry in folder.iterdir() if folder.is_dir() else ():  # so that other includes are found
                if entry.name not in staged:
                    os.symlink(entry, Path(copy) / entry.name)
            for name, data in staged.items():
                (Path(copy) / name).write_bytes(data)
            result = stage.ctx.runner.run(["kitty", "+runpy", _KITTY_CHECK, f"{copy}/kitty.conf"], effect=False,
                                          env={"KITTY_CONFIG_DIRECTORY": copy})
            if result.code == 127:
                return []
            try:
                bad = json.loads(result.out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                return [Problem(self.id, "kitty could not check its config", result.err.strip()[-200:], fatal=False)]
        problems = []
        for file, number, message in bad:
            name = os.path.relpath(file, copy) if file.startswith(copy) else file
            place = f"{stage.ctx.tilde(folder / name)}:{number}"
            if name == self.own_name:
                return [Problem(self.id, f"this kitty does not accept the theme: {message} ({place})",
                                "Update kitty, or leave it out with --skip kitty.")]
            problems.append(Problem(self.id, f"kitty already had a problem at {place}: {message}", fatal=False))
        return problems[:3]

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        """SIGUSR1 is kitty's documented way to reload; unlike `kitten @` it needs no remote control."""
        signal_programs(ctx, ("kitty", ".kitty-wrapped"), signal.SIGUSR1)
        opacity = [_kitty_values((data or b"").decode("utf-8", "replace"), "background_opacity") for change in files
                   if change.path == self.own(ctx) for data in (change.before, change.after)]
        main = (fsio.read_bytes(self.folder(ctx) / "kitty.conf") or b"").decode("utf-8", "replace")
        if opacity and opacity[0] != opacity[1] and _kitty_values(main, "dynamic_background_opacity")[-1:] != ["yes"]:
            return ["Restart kitty to see its new opacity."]
        return []

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "kitty.conf", self.id)
        stage.delete(self.own(stage.ctx))


def _kitty_values(text: str, key: str) -> list[str]:
    return [value.strip() for value in re.findall(rf"^[ \t]*{key}[ \t]+(.+)$", text, re.M)]


# ---- Alacritty
_OFF = "# Onigiri sets this now: "
Leaves = dict[tuple[str, ...], Any]


def _skip_string(text: str, i: int) -> int:
    """The position after the TOML string that starts at i, or the end of the text if nothing closes it."""
    quote = text[i] * 3 if text.startswith(text[i] * 3, i) else text[i]
    i += len(quote)
    while i < len(text) and not text.startswith(quote, i):
        i += 2 if quote[0] == '"' and text[i] == "\\" else 1
    i += len(quote)
    while len(quote) == 3 and text.startswith(quote[0], i):  # """a"""" ends with a quote of its own
        i += 1
    return i


def _tokens(text: str, i: int) -> Iterator[tuple[int, int]]:
    """Start and end of every piece of TOML from i on. Strings are one piece, comments and spaces are left out."""
    while i < len(text):
        if text[i] in "\"'":
            start, i = i, _skip_string(text, i)
            yield start, i
        elif text[i] == "#":
            i = text.find("\n", i) if text.find("\n", i) >= 0 else len(text)
        else:
            if text[i] not in " \t\r":
                yield i, i + 1
            i += 1


def _statements(text: str) -> Iterator[tuple[int, int]]:
    """The lines of a valid TOML file, those that belong together (arrays over several lines) as one."""
    start = 0
    while start < len(text):
        depth, end = 0, len(text)
        for a, b in _tokens(text, start):
            if text[a:b] in ("[", "{"):
                depth += 1
            elif text[a:b] in ("]", "}"):
                depth -= 1
            elif text[a] == "\n" and not depth:
                end = b
                break
        yield start, end
        start = end


def _leaves(tree: dict[str, Any], path: tuple[str, ...] = ()) -> Leaves:
    """Flat view of nested tables: ("colors", "primary", "background") -> value."""
    found: Leaves = {}
    for key, value in tree.items():
        here = (*path, key)
        if isinstance(value, dict) and value:
            found |= _leaves(value, here)
        elif here == ("cursor", "style") and isinstance(value, str):  # short for { shape = "..." }
            found[*here, "shape"] = value
        else:
            found[here] = value
    return found


def _read_toml(text: str) -> Iterator[tuple[int, int, bool, Leaves]]:
    """Every statement of a valid TOML file: start, end, whether it is a [table], and what it sets, with full names."""
    table: tuple[str, ...] = ()
    for start, end in _statements(text):
        parsed = tomllib.loads(text[start:end])
        if text[start:end].lstrip().startswith("["):
            [(table, value)] = _leaves(parsed).items()
            if isinstance(value, list):  # [[array of tables]]: never ours
                table = (*table, "[]")
            yield start, end, True, {table: None}
        else:
            yield start, end, False, _leaves(parsed, table)


def _parses(text: str) -> bool:
    try:
        tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError):
        return False
    return True


def _toml(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml, value)) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml(k)} = {_toml(v)}" for k, v in value.items()) + " }"
    return str(value)


def _switch_off(text: str, ours: Leaves) -> tuple[str, Leaves]:
    """Comment out settings that would win over ours. Also returns what else stood on those lines and is still wanted:
    `normal = { family = "X", style = "Medium" }` may lose its family, but not its style."""
    wanted = set(ours)
    if ("cursor", "style", "blinking") in ours:  # `style = "Beam"` would replace the whole table
        wanted.add(("cursor", "style", "shape"))
    done, kept = "", {}
    for start, end, header, leaves in _read_toml(text):
        piece = text[start:end]
        if not header and not wanted.isdisjoint(leaves):
            kept |= {leaf: value for leaf, value in leaves.items() if leaf not in ours}
            tail = "\n" if piece.endswith("\n") else ""
            piece = "\n".join(_OFF + line for line in piece.removesuffix("\n").split("\n")) + tail
        done += piece
    return done, kept


def _switch_on(text: str) -> str:
    """Undo _switch_off. A setting that you wrote again in the meantime counts; the old line is then dropped."""
    everything = re.sub(f"^{_OFF}", "", text, flags=re.M)
    if _parses(everything) or not _parses(text):
        return everything
    done, rest = "", text
    while match := re.search(rf"(?:^{_OFF}.*(?:\n|\Z))+", rest, re.M):
        done, off, rest = done + rest[:match.start()], re.sub(f"^{_OFF}", "", match[0], flags=re.M), rest[match.end():]
        for start, end in _statements(off):
            if _parses(done + off[start:end] + rest):
                done += off[start:end]
    return done + rest


def _add_import(text: str, name: str) -> str | None:
    """Put the file last in `import`, where it wins over other imports. None if there is no [general] table yet."""
    found = list(_read_toml(text))
    for wanted in (("general", "import"), ("import",)):  # the second is how it was before Alacritty 0.14
        for start, end, _, leaves in found:
            if list(leaves) == [wanted] and isinstance(leaves[wanted], list):
                pieces = [(a, b) for a, b in _tokens(text[:end], start) if text[a] != "\n"]
                last = next(b for a, b in reversed(pieces[:-1]) if text[a] != ",")
                return text[:last] + (f', "{name}"' if leaves[wanted] else f' "{name}" ') + text[last:]
    for _, end, header, leaves in found:
        if header and ("general",) in leaves:
            head = text[:end] if text[:end].endswith("\n") else text[:end] + "\n"
            return f'{head}import = ["{name}"]\n{text[end:]}'
    return None


def _remove_import(text: str, name: str) -> str:
    quoted = re.escape(f'"{name}"')
    for pattern in (rf"^import = \[{quoted}\]\n", rf",\s*{quoted}", rf"{quoted}\s*,\s*", rf" {quoted} ", quoted):
        text = re.sub(pattern, "", text, flags=re.M)
    return text


class Alacritty(_Terminal):
    id = "alacritty"
    name = "Alacritty"
    program = "alacritty"
    own_name = "onigiri.toml"
    summary = "Colours; font, padding, opacity and cursor if the theme sets them."

    def main(self, ctx: Ctx) -> Path:
        places = (ctx.config / "alacritty/alacritty.toml", ctx.config / "alacritty.toml", ctx.home / ".alacritty.toml")
        return next((path for path in places if path.exists()), places[0])

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx), ctx.config / "alacritty.toml", ctx.home / ".alacritty.toml"])

    def settings(self, theme: Theme) -> Leaves:
        t = theme.get
        background, overlay = t("terminal.background"), t("colors.overlay")
        ours: Leaves = {}

        def put(table: str, **values: Any) -> None:
            ours.update({(*table.split("."), key): value for key, value in values.items() if value is not None})

        padding, font, blink = t("terminal.padding"), t("terminal.font"), t("terminal.cursor_blink")
        put("window", opacity=t("terminal.opacity"))
        put("window.padding", x=padding, y=padding)
        put("font", size=t("terminal.font_size"))
        for style in ("normal", "bold", "italic", "bold_italic"):
            put(f"font.{style}", family=font)
        put("cursor.style", shape=(t("terminal.cursor_shape") or "").capitalize() or None,
            blinking=None if blink is None else "On" if blink else "Off")
        put("colors.primary", background=background, foreground=t("terminal.foreground"))
        put("colors.cursor", text=t("terminal.cursor_text"), cursor=t("terminal.cursor"))
        put("colors.vi_mode_cursor", text=c.readable_on(t("colors.secondary")), cursor=t("colors.secondary"))
        put("colors.selection", text=t("terminal.selection_fg"), background=t("terminal.selection_bg"))
        for table, colour in (("search.matches", t("colors.secondary")), ("search.focused_match", t("colors.accent")),
                              ("hints.start", t("colors.accent")), ("hints.end", t("colors.secondary"))):
            put(f"colors.{table}", foreground=c.readable_on(colour), background=colour)
        put("colors.footer_bar", foreground=c.ensure_contrast(t("colors.text"), overlay), background=overlay)
        put("colors.normal", **dict(zip(ANSI, theme.ansi)))
        put("colors.bright", **dict(zip(ANSI, theme.ansi[8:])))
        return ours

    def render(self, theme: Theme, stage: Stage) -> None:
        main, own = self.main(stage.ctx), self.own(stage.ctx)
        name, shown = stage.ctx.tilde(own), stage.ctx.tilde(main)
        self._clean(stage)
        try:
            text = stage.read(main) or ""
            tomllib.loads(text)
        except (tomllib.TOMLDecodeError, RecursionError) as error:
            raise TargetError(f"{shown} has a mistake: {error}",
                              "Fix that line first; Alacritty ignores the file until then.") from None
        ours = self.settings(theme)
        text, kept = _switch_off(text, ours)
        stage.write(own, f"# {HEADER}\n{self._layout({**ours, **kept})}")
        hooked = _add_import(text, name)
        stage.write(main, text if hooked is None else hooked)
        if hooked is None:
            stage.set_block(main, self.id, f'[general]\nimport = ["{name}"]', comment="#")
        self._verify(stage.read(main) or "", name, shown, ours)

    @staticmethod
    def _layout(leaves: Leaves) -> str:
        tables: dict[tuple[str, ...], list[str]] = {}
        for (*table, key), value in leaves.items():
            tables.setdefault(tuple(table), []).append(f"{_bare(key)} = {_toml(value)}")
        return "".join(f"\n[{'.'.join(map(_bare, table))}]\n" + "\n".join(lines) + "\n" for table, lines in tables.items())

    @staticmethod
    def _verify(text: str, name: str, shown: str, ours: Leaves) -> None:
        """Rare ways to write [general] cannot be extended. Better to say so than to leave a file Alacritty cannot read."""
        config = tomllib.loads(text) if _parses(text) else {}
        imports = config.get("general", {}).get("import") or config.get("import") or [None]
        if imports[-1] != name or ours.keys() & _leaves(config).keys():
            raise TargetError(f"{shown} is written in a way Onigiri cannot add to",
                              f'Write its general settings below a [general] line, with import = ["{name}"] among them.')

    def _clean(self, stage: Stage) -> None:
        """Your alacritty.toml as it was, with every setting switched on again."""
        main = self.main(stage.ctx)
        stage.remove_block(main, self.id)
        text = stage.read(main)
        if text is not None:
            stage.write(main, _switch_on(_remove_import(text, stage.ctx.tilde(self.own(stage.ctx)))))

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        """Alacritty watches its files by itself, unless told not to."""
        text = (fsio.read_bytes(self.main(ctx)) or b"").decode("utf-8", "replace")
        config = tomllib.loads(text) if _parses(text) else {}
        if config.get("general", {}).get("live_config_reload", config.get("live_config_reload")) is False:
            return ["Open a new Alacritty window to see the change; live_config_reload is off in your config."]
        return []

    def eject(self, stage: Stage) -> None:
        self._clean(stage)
        stage.delete(self.own(stage.ctx))


def _bare(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else _toml(key)


# ---- foot
class Foot(_Terminal):
    id = "foot"
    name = "foot"
    program = "foot"
    own_name = "onigiri.ini"
    summary = "Colours; font, padding, opacity and cursor if the theme sets them."
    restart = "Open a new foot window to see the change. If you use footclient, restart the foot server."

    def render(self, theme: Theme, stage: Stage) -> None:
        main, own = self.folder(stage.ctx) / "foot.ini", self.own(stage.ctx)
        yours = (stage.read(main) or "").partition("# >>> onigiri foot")[0]
        stage.write(own, self.config(theme, yours, self._old(stage.ctx)))
        stage.set_block(main, self.id, f"[main]\ninclude={stage.ctx.tilde(own)}", comment="#")

    @staticmethod
    def _old(ctx: Ctx) -> bool:
        """foot 1.26 split [colors] into [colors-dark] and [colors-light], and 1.28 refuses the old name."""
        version = re.search(r"version: (\d+)\.(\d+)", ctx.runner.run(["foot", "--version"], effect=False, timeout=5).out)
        return bool(version) and (int(version[1]), int(version[2])) < (1, 26)

    def config(self, theme: Theme, yours: str, old: bool) -> str:
        t = theme.get
        bare = lambda key: c.bare(t(key))  # noqa: E731
        font, size, padding, blink = (t(f"terminal.{key}") for key in ("font", "font_size", "padding", "cursor_blink"))
        text = [] if old else [f"initial-color-theme={theme.mode}"]
        if font or size:
            text.append(f"font={font_pattern(ini_value(yours, 'font'), 'monospace:size=8', font, size)}")
            for key, option in (("bold", "weight=bold"), ("italic", "slant=italic"), ("bold-italic", "weight=bold:slant=italic")):
                now = ini_value(yours, f"font-{key}")
                if now:  # it would stay behind in the old font
                    text.append(f"font-{key}={font_pattern(now, '', font and f'{font}:{option}', size)}")
        if padding is not None:
            centred = " ".join((ini_value(yours, "pad") or "").split()[1:])
            text.append(f"pad={padding}x{padding} {centred}".rstrip())
        cursor = [f"style={t('terminal.cursor_shape')}"] if t("terminal.cursor_shape") else []
        if blink is not None:
            cursor.append(f"blink={'yes' if blink else 'no'}")
        accent, secondary = t("colors.accent"), t("colors.secondary")
        colours = [f"foreground={bare('terminal.foreground')}", f"background={bare('terminal.background')}",
                   f"cursor={bare('terminal.cursor_text')} {bare('terminal.cursor')}",
                   f"selection-foreground={bare('terminal.selection_fg')}",
                   f"selection-background={bare('terminal.selection_bg')}",
                   f"urls={c.bare(c.ensure_contrast(secondary, t('terminal.background'), 3))}",
                   f"jump-labels={c.bare(c.readable_on(accent))} {c.bare(accent)}",
                   f"scrollback-indicator={c.bare(c.readable_on(secondary))} {c.bare(secondary)}", "",
                   *(f"regular{i}={c.bare(theme.ansi[i])}" for i in range(8)), "",
                   *(f"bright{i}={c.bare(theme.ansi[i + 8])}" for i in range(8))]
        if t("terminal.opacity") is not None:
            colours.insert(2, f"alpha={t('terminal.opacity'):g}")
        if t("terminal.blur") is not None and not old:
            colours.insert(2, f"blur={'yes' if t('terminal.blur') else 'no'}")
        parts = [("main", text), ("cursor", cursor), ("colors" if old else f"colors-{theme.mode}", colours)]
        return f"# {HEADER}\n" + "".join(f"\n[{name}]\n" + "\n".join(lines) + "\n" for name, lines in parts if lines)

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        return check_ini(self, stage, "foot", self.own(stage.ctx), self.folder(stage.ctx) / "foot.ini")

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "foot.ini", self.id)
        stage.delete(self.own(stage.ctx))


# ---- Ghostty
class Ghostty(_Terminal):
    id = "ghostty"
    name = "Ghostty"
    program = "ghostty"
    own_name = "onigiri.conf"
    summary = "Colours; font, padding, opacity and cursor if the theme sets them."

    def main(self, ctx: Ctx) -> Path:
        """Ghostty 1.2.3 renamed the file. Both are read, the new one last."""
        new = self.folder(ctx) / "config.ghostty"
        return new if new.exists() else self.folder(ctx) / "config"

    def render(self, theme: Theme, stage: Stage) -> None:
        main = self.main(stage.ctx)
        for path in (self.folder(stage.ctx) / name for name in ("config", "config.ghostty")):
            if path != main:
                stage.remove_block(path, self.id)
        stage.write(self.own(stage.ctx), self.config(theme))
        stage.set_block(main, self.id, f"config-file = ?{self.own_name}", comment="#")
        shape = theme.get("terminal.cursor_shape")
        if shape not in (None, "beam") and "no-cursor" not in (stage.read(main) or ""):
            stage.notes.append(f"Ghostty shows a thin cursor at the prompt instead of the {shape}. "
                               f"Add shell-integration-features = no-cursor to {stage.ctx.tilde(main)} to change that.")

    def config(self, theme: Theme) -> str:
        t = theme.get

        def optional(key: str, setting: str, show=lambda v: f"{v:g}") -> list[str]:
            return [] if t(setting) is None else [f"{key} = {show(t(setting))}"]

        on = lambda value: "true" if value else "false"  # noqa: E731
        font = [f"font-family{style} = \"\"" for style in ("", "-bold", "-italic", "-bold-italic")]  # families add up
        font = [*font, f"font-family = {t('terminal.font')}"] if t("terminal.font") else []
        padding = lambda px: str(round(points(px)))  # noqa: E731
        return f"# {HEADER}\n\n" + groups(
            ("Base", [f"foreground = {t('terminal.foreground')}", f"background = {t('terminal.background')}",
                      f"selection-foreground = {t('terminal.selection_fg')}",
                      f"selection-background = {t('terminal.selection_bg')}"]),
            ("Cursor", [f"cursor-color = {t('terminal.cursor')}", f"cursor-text = {t('terminal.cursor_text')}",
                        *optional("cursor-style", "terminal.cursor_shape", lambda s: "bar" if s == "beam" else s),
                        *optional("cursor-style-blink", "terminal.cursor_blink", on)]),
            ("Text", [*font, *optional("font-size", "terminal.font_size"),
                      *optional("minimum-contrast", "terminal.min_contrast")]),
            ("Window", [f"split-divider-color = {t('colors.border')}", f"unfocused-split-fill = {t('terminal.background')}",
                        *optional("background-opacity", "terminal.opacity"), *optional("background-blur", "terminal.blur", on),
                        *optional("window-padding-x", "terminal.padding", padding),
                        *optional("window-padding-y", "terminal.padding", padding)]),
            ("Palette", [f"palette = {i}={colour}" for i, colour in enumerate(theme.ansi)]))

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        with tempfile.TemporaryDirectory(prefix="onigiri-") as folder:
            copy = Path(folder) / self.own_name
            copy.write_text(stage.read(self.own(stage.ctx)) or "")
            result = stage.ctx.runner.run(["ghostty", "+validate-config", f"--config-file={copy}"], effect=False)
        if result.ok or result.code == 127:
            return []
        said = " ".join((result.out + result.err).replace(f"{copy}:", "line ").split())[:200]
        return [Problem(self.id, f"this Ghostty does not accept the theme: {said}",
                        "Update Ghostty, or leave it out with --skip ghostty.")]

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        signal_programs(ctx, ("ghostty", ".ghostty-wrapped"), signal.SIGUSR2)  # since 1.2; older ones do not listen
        return []

    def eject(self, stage: Stage) -> None:
        for name in ("config", "config.ghostty"):
            stage.remove_block(self.folder(stage.ctx) / name, self.id)
        stage.delete(self.own(stage.ctx))


# ---- WezTerm
_WEZTERM_CALL = "require('onigiri').apply_to_config({})"
_WEZTERM_RETURN = re.compile(r"^return[ \t]+([A-Za-z_]\w*)[ \t]*;?(?=\s*(?:--[^\n]*(?:\n\s*|\Z))*\Z)", re.M)


class WezTerm(_Terminal):
    """WezTerm's config is a Lua program. Its documented way to split it up is a module with an apply_to_config function."""

    id = "wezterm"
    name = "WezTerm"
    program = "wezterm"
    own_name = "onigiri.lua"
    summary = "Colours and tabs; font, padding, opacity and cursor if the theme sets them."

    def main(self, ctx: Ctx) -> Path:
        old = ctx.home / ".wezterm.lua"  # wins over the other if both exist
        return old if old.exists() else self.folder(ctx) / "wezterm.lua"

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx), ctx.home / ".wezterm.lua"])

    def render(self, theme: Theme, stage: Stage) -> None:
        main = self.main(stage.ctx)
        stage.write(self.own(stage.ctx), self.config(theme))
        stage.remove_block(main, self.id)
        text = stage.read(main) or ""
        if not text.strip():
            stage.set_block(main, self.id, "local config = require('wezterm').config_builder()\n"
                            f"{_WEZTERM_CALL.format('config')}\nreturn config", comment="--")
            return
        end = _WEZTERM_RETURN.search(text)
        if end:
            # let set_block write its marks at the end of the part before `return`, then put the parts together
            stage.write(main, text[:end.start()])
            stage.set_block(main, self.id, _WEZTERM_CALL.format(end[1]), comment="--")
            head = text[:end.start()]
            block = (stage.read(main) or "")[len(head):].lstrip("\n")
            stage.write(main, head + block + text[end.start():])
        elif "require('onigiri')" not in text and 'require("onigiri")' not in text:
            stage.notes.append(f"WezTerm is not themed yet: {stage.ctx.tilde(main)} does not end with `return config`. "
                               f"Add this before you return your config: {_WEZTERM_CALL.format('config')}")

    def config(self, theme: Theme) -> str:
        t = theme.get
        accent, overlay, surface = t("colors.accent"), t("colors.overlay"), t("colors.surface")
        tab = lambda background, text: f"{{ bg_color = '{background}', fg_color = '{text}' }}"  # noqa: E731
        quiet = tab(overlay, c.ensure_contrast(t("colors.subtext"), overlay, 4.5))
        active = tab(accent, t("colors.accent_text"))
        lines = ["  config.colors = {",
                 f"    foreground = '{t('terminal.foreground')}',", f"    background = '{t('terminal.background')}',",
                 f"    cursor_bg = '{t('terminal.cursor')}',", f"    cursor_border = '{t('terminal.cursor')}',",
                 f"    cursor_fg = '{t('terminal.cursor_text')}',",
                 f"    selection_bg = '{t('terminal.selection_bg')}',", f"    selection_fg = '{t('terminal.selection_fg')}',",
                 f"    split = '{t('colors.border')}',", f"    scrollbar_thumb = '{t('colors.border')}',",
                 "    ansi = {", *(f"      '{colour}'," for colour in theme.ansi[:8]), "    },",
                 "    brights = {", *(f"      '{colour}'," for colour in theme.ansi[8:]), "    },",
                 "    tab_bar = {", f"      background = '{surface}',", f"      active_tab = {active},",
                 f"      inactive_tab = {quiet},", f"      inactive_tab_hover = {active},",
                 f"      new_tab = {quiet},", f"      new_tab_hover = {active},", "    },", "  }",
                 "  local frame = config.window_frame or {}", f"  frame.active_titlebar_bg = '{surface}'",
                 f"  frame.inactive_titlebar_bg = '{surface}'", "  config.window_frame = frame"]
        if t("terminal.opacity") is not None:
            lines.append(f"  config.window_background_opacity = {t('terminal.opacity'):g}")
        if t("terminal.padding") is not None:
            sides = ", ".join(f"{side} = {t('terminal.padding')}" for side in ("left", "right", "top", "bottom"))
            lines.append(f"  config.window_padding = {{ {sides} }}")
        if t("terminal.font"):
            lines.append(f"  config.font = wezterm.font('{t('terminal.font')}')")
        if t("terminal.font_size"):
            lines.append(f"  config.font_size = {t('terminal.font_size'):g}")
        shape, blink = t("terminal.cursor_shape"), t("terminal.cursor_blink")
        if shape or blink is not None:  # one setting for both, so the other half comes from your config
            shapes = {"block": "Block", "beam": "Bar", "underline": "Underline"}
            pace = "(cursor:match('^Blinking') or 'Steady')" if blink is None else "'Blinking'" if blink else "'Steady'"
            form = f"'{shapes[shape]}'" if shape else "cursor:gsub('^Blinking', ''):gsub('^Steady', '')"
            lines += ["  local cursor = config.default_cursor_style or 'SteadyBlock'",
                      f"  config.default_cursor_style = {pace} .. {form}"]
        return (f"-- {HEADER}\nlocal wezterm = require 'wezterm'\nlocal M = {{}}\n\nfunction M.apply_to_config(config)\n"
                + "\n".join(lines) + "\nend\n\nreturn M\n")

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.main(stage.ctx), self.id)
        stage.delete(self.own(stage.ctx))


TARGETS: tuple[Target, ...] = (Kitty(), Alacritty(), Foot(), Ghostty(), WezTerm())
